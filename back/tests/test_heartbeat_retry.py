"""Tests heartbeat + retry reseau + cleanup au boot (fix statuts migration)."""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.schema_migrator import (
    HEARTBEAT_INTERVAL_SEC,
    NETWORK_RETRY_MAX,
    SchemaMigrationPlan,
    SchemaMigrator,
    _is_transient_network_error,
)
from metadata.schema_migration_state import (
    SchemaRunStatus,
    SchemaRunStore,
    SchemaStrategy,
    TableMigrationStatus,
)


@pytest.fixture
def store(tmp_path: Path) -> SchemaRunStore:
    return SchemaRunStore(tmp_path / "hb.db")


# ---------- _is_transient_network_error ----------

def test_transient_connection_refused():
    assert _is_transient_network_error(ConnectionError("Connection refused"))


def test_transient_timeout():
    assert _is_transient_network_error(TimeoutError("timed out"))


def test_transient_runtime_message():
    """Message avec 'connection reset' -> transient meme si classe generique."""
    assert _is_transient_network_error(RuntimeError("Connection reset by peer"))


def test_non_transient_type_mismatch():
    assert not _is_transient_network_error(
        ValueError("type Int32 incompatible avec Int64")
    )


def test_non_transient_syntax_error():
    assert not _is_transient_network_error(
        SyntaxError("CREATE TABLE : unexpected token")
    )


# ---------- heartbeat ----------

def test_heartbeat_sets_timestamp(store):
    run = store.create_run("p", "g", SchemaStrategy.skip_existing)
    assert run.heartbeat_at is None
    store.heartbeat(run.id)
    refreshed = store.get_run(run.id)
    assert refreshed.heartbeat_at is not None


def test_mark_stale_runs_paused_catches_old_running(store):
    """Un run 'running' sans heartbeat recent -> passe a 'paused'."""
    run = store.create_run("p", "g", SchemaStrategy.skip_existing)
    # heartbeat ancien
    from datetime import datetime, timezone, timedelta
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
    with store._connect() as conn:
        conn.execute("UPDATE schema_runs SET heartbeat_at=? WHERE id=?", (old, run.id))

    stale_ids = store.mark_stale_runs_paused(threshold_seconds=180)
    assert run.id in stale_ids
    refreshed = store.get_run(run.id)
    assert refreshed.status == SchemaRunStatus.paused
    assert refreshed.finished_at is not None


def test_mark_stale_runs_paused_ignores_fresh(store):
    """Un run avec heartbeat recent n'est pas touche."""
    run = store.create_run("p", "g", SchemaStrategy.skip_existing)
    store.heartbeat(run.id)
    stale_ids = store.mark_stale_runs_paused(threshold_seconds=60)
    assert run.id not in stale_ids
    refreshed = store.get_run(run.id)
    assert refreshed.status == SchemaRunStatus.running


def test_mark_stale_runs_paused_ignores_non_running(store):
    """Seuls les runs 'running' sont candidats au cleanup."""
    run = store.create_run("p", "g", SchemaStrategy.skip_existing)
    store.finish_run(run.id, SchemaRunStatus.completed)
    stale_ids = store.mark_stale_runs_paused(threshold_seconds=0)
    assert run.id not in stale_ids


# ---------- retry reseau dans _migrate_one_table_with_retry ----------

def _make_table_row(store, pg_schema="p", pg_table="t"):
    """Helper : cree un run + 1 table en pending et retourne l'objet."""
    run = store.create_run(pg_schema, "g", SchemaStrategy.skip_existing)
    row = store.add_table(run.id, pg_schema, pg_table, "g", pg_table, rows_est=100)
    return run, row


def test_retry_succeeds_on_second_attempt(store, tmp_path):
    """1 echec reseau puis succes -> table marquee ok."""
    run, row = _make_table_row(store)

    attempts = {"n": 0}

    def fake_mgr_run(self, plan_table, progress_cb=None):
        from core.migration_manager import MigrationReport
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ConnectionError("Connection reset by peer")
        return MigrationReport(
            migration_id=42, rows_copied=50, batches=1, duration_s=0.1,
            status="completed", last_error=None, ignored_columns=[],
        )

    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    plan = SchemaMigrationPlan("p", "g", SchemaStrategy.skip_existing)
    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch("core.schema_migrator.MigrationManager.run", fake_mgr_run), \
         patch("core.schema_migrator.time.sleep"):   # on n'attend pas 1s en test
        MockAnalyzer.return_value.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        mig._migrate_one_table_with_retry(run.id, row, plan)

    assert attempts["n"] == 2
    tables = store.list_tables(run.id)
    assert tables[0].status == TableMigrationStatus.ok
    assert tables[0].rows_copied == 50


def test_retry_exhausted_marks_failed(store, tmp_path):
    """NETWORK_RETRY_MAX echecs reseau -> table marquee failed avec message."""
    run, row = _make_table_row(store)

    def fake_mgr_run(self, plan_table, progress_cb=None):
        raise ConnectionError("Connection refused")

    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    plan = SchemaMigrationPlan("p", "g", SchemaStrategy.skip_existing)
    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch("core.schema_migrator.MigrationManager.run", fake_mgr_run), \
         patch("core.schema_migrator.time.sleep"):
        MockAnalyzer.return_value.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        mig._migrate_one_table_with_retry(run.id, row, plan)

    tables = store.list_tables(run.id)
    assert tables[0].status == TableMigrationStatus.failed
    assert "Connection refused" in (tables[0].error or "") or \
           "Retries epuises" in (tables[0].error or "")


def test_no_retry_on_permanent_error(store, tmp_path):
    """Une erreur non transiente (SyntaxError SQL) -> echec immediat, pas de retry."""
    run, row = _make_table_row(store)
    attempts = {"n": 0}

    def fake_mgr_run(self, plan_table, progress_cb=None):
        attempts["n"] += 1
        raise ValueError("type Int32 incompatible avec Int64")

    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    plan = SchemaMigrationPlan("p", "g", SchemaStrategy.skip_existing)
    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch("core.schema_migrator.MigrationManager.run", fake_mgr_run), \
         patch("core.schema_migrator.time.sleep"):
        MockAnalyzer.return_value.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        mig._migrate_one_table_with_retry(run.id, row, plan)

    assert attempts["n"] == 1  # pas de retry
    tables = store.list_tables(run.id)
    assert tables[0].status == TableMigrationStatus.failed
