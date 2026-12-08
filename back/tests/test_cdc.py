"""Tests des strategies CDC (Phase D).

Les tests n'exigent pas de vrai PG : on patche les methodes qui interrogent
la base pour isoler la logique de detection.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.cdc import (
    ChangeKind,
    FullRefreshStrategy,
    StructuralOnlyStrategy,
    UpdatedAtStrategy,
    _diff_columns,
    make_strategy,
)
from metadata.sync_state import (
    CdcStrategy,
    SyncStateStore,
    WatchedTable,
    WatchStatus,
    compute_columns_hash,
)


@pytest.fixture
def store(tmp_path: Path) -> SyncStateStore:
    return SyncStateStore(tmp_path / "cdc.db")


@pytest.fixture
def watched(store: SyncStateStore) -> WatchedTable:
    return store.add_watched_table(
        pg_schema="public", pg_table="communes",
        ch_database="geocube", ch_table="communes",
        strategy=CdcStrategy.updated_at,
        key_column="updated_at",
    )


# ---------- diff ----------

def test_diff_detects_added_column():
    import json
    old = json.dumps([{"name": "a", "type": "int4", "nullable": False}])
    new = [
        {"name": "a", "type": "int4", "nullable": False},
        {"name": "b", "type": "text", "nullable": True},
    ]
    d = _diff_columns(old, new)
    assert len(d["added"]) == 1 and d["added"][0]["name"] == "b"
    assert d["removed"] == [] and d["modified"] == []


def test_diff_detects_removed_column():
    import json
    old = json.dumps([
        {"name": "a", "type": "int4", "nullable": False},
        {"name": "b", "type": "text", "nullable": True},
    ])
    new = [{"name": "a", "type": "int4", "nullable": False}]
    d = _diff_columns(old, new)
    assert len(d["removed"]) == 1 and d["removed"][0]["name"] == "b"


def test_diff_detects_type_change():
    import json
    old = json.dumps([{"name": "a", "type": "int4", "nullable": False}])
    new = [{"name": "a", "type": "int8", "nullable": False}]
    d = _diff_columns(old, new)
    assert len(d["modified"]) == 1
    assert d["modified"][0]["before"]["type"] == "int4"


def test_diff_detects_nullable_change():
    import json
    old = json.dumps([{"name": "a", "type": "int4", "nullable": False}])
    new = [{"name": "a", "type": "int4", "nullable": True}]
    d = _diff_columns(old, new)
    assert len(d["modified"]) == 1


# ---------- StructuralOnly ----------

def test_structural_only_detects_no_change_on_first_snapshot(store, watched):
    """Premier snapshot : pas de 'change' car il n'y a pas d'ancien."""
    cols = [{"name": "id", "type": "int4", "nullable": False}]
    with patch("core.cdc._current_columns", return_value=cols):
        strat = StructuralOnlyStrategy(pg=MagicMock(), store=store)
        report = strat.detect_changes(watched)
    assert report.kind == ChangeKind.none
    # Mais un snapshot a ete enregistre
    assert store.latest_snapshot("public", "communes") is not None


def test_structural_only_detects_added_column(store, watched):
    cols_v1 = [{"name": "id", "type": "int4", "nullable": False}]
    cols_v2 = cols_v1 + [{"name": "ville", "type": "text", "nullable": True}]
    pg_mock = MagicMock()
    with patch("core.cdc._current_columns", return_value=cols_v1):
        strat = StructuralOnlyStrategy(pg=pg_mock, store=store)
        strat.detect_changes(watched)  # 1er snapshot
    with patch("core.cdc._current_columns", return_value=cols_v2):
        report = strat.detect_changes(watched)
    assert report.kind == ChangeKind.structural
    assert report.structural_diff is not None
    assert len(report.structural_diff["added"]) == 1


# ---------- UpdatedAtStrategy ----------

def test_updated_at_requires_key_column(store):
    """Sans key_column, la strategie renvoie unknown proprement."""
    watched = store.add_watched_table(
        "public", "no_key", "geocube", "no_key",
        CdcStrategy.updated_at, key_column=None,
    )
    strat = UpdatedAtStrategy(pg=MagicMock(), store=store)
    report = strat.detect_changes(watched)
    assert report.kind == ChangeKind.unknown
    assert "key_column" in report.details


def test_updated_at_detects_new_rows(store, watched):
    """Simule que 42 lignes ont ete ajoutees depuis le dernier cursor."""
    # DDL identique
    cols = [{"name": "id", "type": "int4", "nullable": False},
            {"name": "updated_at", "type": "timestamp", "nullable": False}]

    # Mock de la connexion PG pour renvoyer n=42
    pg_mock = MagicMock()
    conn_mock = MagicMock()
    cur_mock = MagicMock()
    cur_mock.fetchone.return_value = {"n": 42}
    conn_mock.cursor.return_value.__enter__.return_value = cur_mock
    pg_mock.connect.return_value.__enter__.return_value = conn_mock

    with patch("core.cdc._current_columns", return_value=cols):
        strat = UpdatedAtStrategy(pg=pg_mock, store=store)
        report = strat.detect_changes(watched)
    assert report.kind == ChangeKind.rows
    assert report.rows_added_est == 42


def test_updated_at_zero_changes(store, watched):
    cols = [{"name": "id", "type": "int4", "nullable": False},
            {"name": "updated_at", "type": "timestamp", "nullable": False}]
    pg_mock = MagicMock()
    conn_mock = MagicMock()
    cur_mock = MagicMock()
    cur_mock.fetchone.return_value = {"n": 0}
    conn_mock.cursor.return_value.__enter__.return_value = cur_mock
    pg_mock.connect.return_value.__enter__.return_value = conn_mock

    with patch("core.cdc._current_columns", return_value=cols):
        strat = UpdatedAtStrategy(pg=pg_mock, store=store)
        report = strat.detect_changes(watched)
    assert report.kind == ChangeKind.none
    assert report.rows_added_est == 0


# ---------- FullRefreshStrategy ----------

def test_full_refresh_refuses_above_threshold(store):
    watched = store.add_watched_table(
        "public", "big_table", "geocube", "big_table",
        CdcStrategy.full_refresh, key_column=None,
    )
    cols = [{"name": "id", "type": "int4", "nullable": False}]
    pg_mock = MagicMock()
    conn_mock = MagicMock()
    cur_mock = MagicMock()
    cur_mock.fetchone.return_value = {"n": 10_000_000}  # > 5M
    conn_mock.cursor.return_value.__enter__.return_value = cur_mock
    pg_mock.connect.return_value.__enter__.return_value = conn_mock

    with patch("core.cdc._current_columns", return_value=cols):
        strat = FullRefreshStrategy(pg=pg_mock, store=store)
        report = strat.detect_changes(watched)
    assert report.kind == ChangeKind.unknown
    assert "trop volumineuse" in report.details


def test_full_refresh_detects_count_change(store):
    watched = store.add_watched_table(
        "public", "small", "geocube", "small",
        CdcStrategy.full_refresh, key_column=None,
    )
    cols = [{"name": "id", "type": "int4", "nullable": False}]
    pg_mock = MagicMock()
    conn_mock = MagicMock()
    cur_mock = MagicMock()
    cur_mock.fetchone.return_value = {"n": 100}
    conn_mock.cursor.return_value.__enter__.return_value = cur_mock
    pg_mock.connect.return_value.__enter__.return_value = conn_mock

    with patch("core.cdc._current_columns", return_value=cols):
        strat = FullRefreshStrategy(pg=pg_mock, store=store)
        strat.detect_changes(watched)  # premiere passe, cursor = count=100

    # 2e passe avec n=150 → rapport rows
    cur_mock.fetchone.return_value = {"n": 150}
    refreshed = store.get_watched("public", "small")
    with patch("core.cdc._current_columns", return_value=cols):
        strat = FullRefreshStrategy(pg=pg_mock, store=store)
        report = strat.detect_changes(refreshed)
    assert report.kind == ChangeKind.rows
    assert report.rows_added_est == 50


# ---------- factory ----------

def test_make_strategy_dispatch(store):
    w_ua = store.add_watched_table("p", "a", "g", "a", CdcStrategy.updated_at, "ts")
    w_fr = store.add_watched_table("p", "b", "g", "b", CdcStrategy.full_refresh)
    w_so = store.add_watched_table("p", "c", "g", "c", CdcStrategy.structural_only)
    pg_mock = MagicMock()
    assert isinstance(make_strategy(w_ua, pg_mock, store), UpdatedAtStrategy)
    assert isinstance(make_strategy(w_fr, pg_mock, store), FullRefreshStrategy)
    assert isinstance(make_strategy(w_so, pg_mock, store), StructuralOnlyStrategy)
