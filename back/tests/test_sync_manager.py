"""Tests de core/sync_manager (Phase E).

Patch PG + CH pour isoler la logique d'orchestration (pas de vraie I/O DB).
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.sync_manager import HARD_SYNC_MAX_ROWS, SyncManager, _coerce_cursor
from metadata.sync_state import (
    CdcStrategy,
    RunStatus,
    SyncStateStore,
    WatchStatus,
)


@pytest.fixture
def store(tmp_path: Path) -> SyncStateStore:
    return SyncStateStore(tmp_path / "sync.db")


@pytest.fixture
def watched_updated(store: SyncStateStore):
    return store.add_watched_table(
        "public", "communes", "geocube", "communes",
        CdcStrategy.updated_at, key_column="updated_at",
    )


@pytest.fixture
def watched_full(store: SyncStateStore):
    return store.add_watched_table(
        "public", "small", "geocube", "small",
        CdcStrategy.full_refresh, key_column="id",
    )


# ---------- _coerce_cursor ----------

def test_coerce_cursor_int():
    assert _coerce_cursor("42") == 42


def test_coerce_cursor_float():
    assert _coerce_cursor("3.14") == pytest.approx(3.14)


def test_coerce_cursor_string():
    assert _coerce_cursor("2026-12-08T00:00:00") == "2026-12-08T00:00:00"


def test_coerce_cursor_none():
    assert _coerce_cursor(None) is None


# ---------- run_incremental ----------

def test_run_incremental_requires_key_column(store):
    """key_column None -> ValueError."""
    watched = store.add_watched_table(
        "p", "no_key", "g", "no_key", CdcStrategy.updated_at, key_column=None,
    )
    mgr = SyncManager(pg=MagicMock(), ch=MagicMock(), store=store)
    with pytest.raises(ValueError, match="key_column"):
        mgr.run_incremental(watched)


def test_run_incremental_rejects_invalid_batch_size(store, watched_updated):
    mgr = SyncManager(pg=MagicMock(), ch=MagicMock(), store=store)
    with pytest.raises(ValueError, match="batch_size"):
        mgr.run_incremental(watched_updated, batch_size=0)
    with pytest.raises(ValueError, match="batch_size"):
        mgr.run_incremental(watched_updated, batch_size=600_000)


def test_run_incremental_rejects_invalid_max_rows(store, watched_updated):
    mgr = SyncManager(pg=MagicMock(), ch=MagicMock(), store=store)
    with pytest.raises(ValueError, match="max_rows"):
        mgr.run_incremental(watched_updated, max_rows=0)
    with pytest.raises(ValueError, match="max_rows"):
        mgr.run_incremental(watched_updated, max_rows=HARD_SYNC_MAX_ROWS + 1)


def test_run_incremental_happy_path(store, watched_updated):
    """2 lots de 5 lignes + lot vide => total 10 lignes inserees."""
    # Rows renvoyees par les 2 appels successifs
    batches = [
        [{"id": i, "updated_at": f"2026-12-08T00:00:0{i}"} for i in range(5)],
        [{"id": i, "updated_at": f"2026-12-08T00:00:1{i}"} for i in range(5)],
        [],
    ]
    call_count = {"n": 0}

    def fake_fetch(self, watched, cursor, limit):
        rows = batches[call_count["n"]]
        call_count["n"] += 1
        new_cursor = rows[-1]["updated_at"] if rows else cursor
        return rows, new_cursor

    pg_mock = MagicMock()
    ch_mock = MagicMock()
    with patch.object(SyncManager, "_fetch_batch", fake_fetch), \
         patch("core.loader.ClickHouseLoader.insert_from_dataframe",
               return_value=MagicMock(rows_inserted=5, duration_ms=10)), \
         patch("core.loader.ClickHouseLoader.ensure_database"):
        mgr = SyncManager(pg=pg_mock, ch=ch_mock, store=store)
        report = mgr.run_incremental(watched_updated, batch_size=5, max_rows=100)

    assert report.status == RunStatus.ok
    assert report.rows_inserted == 10
    refreshed = store.get_watched("public", "communes")
    assert refreshed.cursor_value == "2026-12-08T00:00:14"
    assert refreshed.status == WatchStatus.idle

    # sync_run bien enregistre
    runs = store.list_sync_runs(watched_updated.id)
    assert len(runs) == 1
    assert runs[0].rows_inserted == 10


def test_run_incremental_marks_error_on_failure(store, watched_updated):
    """Si insert leve, le status passe a 'error' et sync_run == failed."""
    def fake_fetch(self, watched, cursor, limit):
        return [{"id": 1, "updated_at": "x"}], "x"

    with patch.object(SyncManager, "_fetch_batch", fake_fetch), \
         patch("core.loader.ClickHouseLoader.ensure_database"), \
         patch("core.loader.ClickHouseLoader.insert_from_dataframe",
               side_effect=RuntimeError("CH offline")):
        mgr = SyncManager(pg=MagicMock(), ch=MagicMock(), store=store)
        report = mgr.run_incremental(watched_updated, batch_size=1)

    assert report.status == RunStatus.failed
    assert "CH offline" in report.error
    refreshed = store.get_watched("public", "communes")
    assert refreshed.status == WatchStatus.error


# ---------- run_full_refresh ----------

def test_run_full_refresh_requires_confirmation_token(store, watched_full):
    mgr = SyncManager(pg=MagicMock(), ch=MagicMock(), store=store)
    with pytest.raises(PermissionError, match="Confirmation invalide"):
        mgr.run_full_refresh(watched_full, confirmation_token="wrong")


def test_run_full_refresh_accepts_correct_token(store, watched_full):
    """Token = 'public.small' attendu. Full refresh truncate puis reload."""
    pg_mock = MagicMock()
    conn_mock = MagicMock()
    cur_mock = MagicMock()
    # 2 lots : 10 rows puis 0 rows
    cur_mock.fetchall.side_effect = [
        [{"id": i} for i in range(10)],
        [],
    ]
    conn_mock.cursor.return_value.__enter__.return_value = cur_mock
    pg_mock.connect.return_value.__enter__.return_value = conn_mock

    with patch("core.loader.ClickHouseLoader.truncate_table") as mock_trunc, \
         patch("core.loader.ClickHouseLoader.ensure_database"), \
         patch("core.loader.ClickHouseLoader.insert_from_dataframe",
               return_value=MagicMock(rows_inserted=10, duration_ms=5)):
        mgr = SyncManager(pg=pg_mock, ch=MagicMock(), store=store)
        report = mgr.run_full_refresh(
            watched_full, confirmation_token="public.small", batch_size=10,
        )

    assert mock_trunc.called                 # TRUNCATE CH bien appele
    assert report.status == RunStatus.ok
    assert report.rows_inserted == 10
    refreshed = store.get_watched("public", "small")
    assert refreshed.cursor_value == "count=10"
