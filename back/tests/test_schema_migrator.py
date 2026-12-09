"""Tests de core/schema_migrator + metadata/schema_migration_state."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.schema_migrator import (
    HARD_SCHEMA_MAX_ROWS,
    SchemaMigrationPlan,
    SchemaMigrator,
)
from metadata.schema_migration_state import (
    SchemaRunStatus,
    SchemaRunStore,
    SchemaStrategy,
    TableMigrationStatus,
)


@pytest.fixture
def store(tmp_path: Path) -> SchemaRunStore:
    return SchemaRunStore(tmp_path / "sched.db")


# ---------- SchemaRunStore ----------

def test_create_run_and_add_tables(store):
    run = store.create_run("public", "geocube", SchemaStrategy.skip_existing, tables_total=2)
    assert run.status == SchemaRunStatus.running
    assert run.cancel_requested is False

    t1 = store.add_table(run.id, "public", "a", "geocube", "a", rows_est=100)
    t2 = store.add_table(run.id, "public", "b", "geocube", "b", rows_est=200)
    assert t1.status == TableMigrationStatus.pending
    assert t2.status == TableMigrationStatus.pending

    tables = store.list_tables(run.id)
    assert len(tables) == 2


def test_cancel_request_and_check(store):
    run = store.create_run("public", "geocube", SchemaStrategy.skip_existing)
    assert store.cancel_requested(run.id) is False
    store.request_cancel(run.id)
    assert store.cancel_requested(run.id) is True


def test_refresh_counters(store):
    run = store.create_run("public", "geocube", SchemaStrategy.skip_existing)
    t1 = store.add_table(run.id, "public", "a", "g", "a")
    t2 = store.add_table(run.id, "public", "b", "g", "b")
    store.mark_table_done(t1.id, TableMigrationStatus.ok, rows_copied=500)
    store.mark_table_done(t2.id, TableMigrationStatus.failed, error="x")
    store.refresh_counters(run.id)
    refreshed = store.get_run(run.id)
    assert refreshed.tables_ok == 1
    assert refreshed.tables_failed == 1
    assert refreshed.rows_total == 500


def test_list_tables_filtered_by_status(store):
    run = store.create_run("p", "g", SchemaStrategy.append)
    a = store.add_table(run.id, "p", "a", "g", "a")
    b = store.add_table(run.id, "p", "b", "g", "b")
    store.mark_table_done(a.id, TableMigrationStatus.ok, rows_copied=10)
    store.mark_table_running(b.id)
    pending = store.list_tables(run.id, status_in=("pending",))
    assert pending == []
    only_ok = store.list_tables(run.id, status_in=("ok",))
    assert len(only_ok) == 1 and only_ok[0].pg_table == "a"


def test_cascade_delete(store):
    """Suppression d'un schema_run -> cascade sur schema_run_tables."""
    import sqlite3
    run = store.create_run("p", "g", SchemaStrategy.skip_existing)
    store.add_table(run.id, "p", "a", "g", "a")
    assert len(store.list_tables(run.id)) == 1
    # Suppression manuelle (pas d'API publique mais la contrainte est testee)
    with sqlite3.connect(store._path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM schema_runs WHERE id=?", (run.id,))
    assert store.list_tables(run.id) == []


# ---------- SchemaMigrator.plan_run ----------

@dataclass
class _FakeTableInfo:
    schema: str
    name: str
    kind: str
    estimated_rows: int
    total_size_bytes: int | None
    table_size_bytes: int | None = 0
    has_primary_key: bool = True
    has_geometry: bool = False
    has_raster: bool = False
    comment: str | None = None


def test_plan_run_filters_views_and_sorts_by_size(store, tmp_path):
    tables = [
        _FakeTableInfo("public", "big", "r", 1_000_000, 10 * 1024**2),
        _FakeTableInfo("public", "small", "r", 100, 1024),
        _FakeTableInfo("public", "a_view", "v", 0, 0),
    ]
    pg_mock = MagicMock()
    ch_mock = MagicMock()
    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer:
        analyzer = MockAnalyzer.return_value
        analyzer.list_tables.return_value = tables
        mig = SchemaMigrator(pg_mock, ch_mock, store, tmp_path / "state.db")
        plan = SchemaMigrationPlan(
            pg_schema="public", ch_database="geocube",
            strategy=SchemaStrategy.skip_existing,
        )
        preview = mig.plan_run(plan)
    assert preview["views_count"] == 1
    assert preview["views_skipped"] == ["a_view"]
    # Sort : small (1024) avant big (10 MiB)
    assert [t.name for t in preview["tables"]] == ["small", "big"]
    assert preview["total_rows_est"] == 1_000_100


def test_plan_run_patterns_include_exclude(store, tmp_path):
    tables = [
        _FakeTableInfo("public", "t_dim_1", "r", 10, 1),
        _FakeTableInfo("public", "t_dim_2", "r", 20, 2),
        _FakeTableInfo("public", "t_fact_main", "r", 1000, 1024),
        _FakeTableInfo("public", "t_trash_old", "r", 50, 50),
    ]
    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer:
        MockAnalyzer.return_value.list_tables.return_value = tables
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        plan = SchemaMigrationPlan(
            pg_schema="public", ch_database="g",
            strategy=SchemaStrategy.skip_existing,
            include_patterns=["t_dim_*", "t_fact_*"],
            exclude_patterns=["t_trash_*"],
        )
        preview = mig.plan_run(plan)
    names = {t.name for t in preview["tables"]}
    assert names == {"t_dim_1", "t_dim_2", "t_fact_main"}


def test_start_run_refuses_plafond_depasse(store, tmp_path):
    tables = [_FakeTableInfo("p", "huge", "r", HARD_SCHEMA_MAX_ROWS + 1, 0)]
    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer:
        MockAnalyzer.return_value.list_tables.return_value = tables
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        plan = SchemaMigrationPlan(
            pg_schema="p", ch_database="g",
            strategy=SchemaStrategy.skip_existing,
            max_rows_total=HARD_SCHEMA_MAX_ROWS,
        )
        with pytest.raises(ValueError, match="Plafond depasse"):
            mig.start_run(plan)


# ---------- execute : erreur d'une table n'interrompt pas la suite ----------

def test_execute_isolates_failures(store, tmp_path):
    tables = [
        _FakeTableInfo("p", "ok1", "r", 10, 1),
        _FakeTableInfo("p", "bad", "r", 10, 1),
        _FakeTableInfo("p", "ok2", "r", 10, 1),
    ]
    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    # MigrationManager.run : echec sur "bad", succes sur les autres
    def fake_mgr_run(self, plan_table, progress_cb=None):
        from core.migration_manager import MigrationReport
        if plan_table.pg_table == "bad":
            return MigrationReport(
                migration_id=99, rows_copied=0, batches=0, duration_s=0.1,
                status="failed", last_error="boom", ignored_columns=[],
            )
        return MigrationReport(
            migration_id=1, rows_copied=10, batches=1, duration_s=0.1,
            status="completed", last_error=None, ignored_columns=[],
        )

    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch("core.schema_migrator.MigrationManager.run", fake_mgr_run):
        analyzer = MockAnalyzer.return_value
        analyzer.list_tables.return_value = tables
        analyzer.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        plan = SchemaMigrationPlan(
            pg_schema="p", ch_database="g",
            strategy=SchemaStrategy.skip_existing,
        )
        run = mig.start_run(plan)
        report = mig.execute(run, plan)

    # 2 OK + 1 KO -> completed_with_errors (nouveau statut)
    assert report.tables_ok == 2
    assert report.tables_failed == 1
    assert report.rows_total == 20
    assert report.status == SchemaRunStatus.completed_with_errors


def test_execute_all_ok_returns_completed(store, tmp_path):
    """100% OK -> status = completed (pas 'ok' legacy)."""
    tables = [_FakeTableInfo("p", f"t{i}", "r", 10, 1) for i in range(3)]
    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    def fake_mgr_run(self, plan_table, progress_cb=None):
        from core.migration_manager import MigrationReport
        return MigrationReport(
            migration_id=1, rows_copied=10, batches=1, duration_s=0.1,
            status="completed", last_error=None, ignored_columns=[],
        )

    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch("core.schema_migrator.MigrationManager.run", fake_mgr_run):
        analyzer = MockAnalyzer.return_value
        analyzer.list_tables.return_value = tables
        analyzer.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        plan = SchemaMigrationPlan("p", "g", SchemaStrategy.skip_existing)
        run = mig.start_run(plan)
        report = mig.execute(run, plan)

    assert report.status == SchemaRunStatus.completed
    assert report.tables_ok == 3
    assert report.tables_failed == 0


def test_execute_all_failed_returns_failed(store, tmp_path):
    """0 OK + >=1 failed -> status = failed."""
    tables = [_FakeTableInfo("p", "a", "r", 10, 1)]
    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    def fake_mgr_run(self, plan_table, progress_cb=None):
        from core.migration_manager import MigrationReport
        return MigrationReport(
            migration_id=1, rows_copied=0, batches=0, duration_s=0.1,
            status="failed", last_error="x", ignored_columns=[],
        )

    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch("core.schema_migrator.MigrationManager.run", fake_mgr_run):
        analyzer = MockAnalyzer.return_value
        analyzer.list_tables.return_value = tables
        analyzer.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        plan = SchemaMigrationPlan("p", "g", SchemaStrategy.skip_existing)
        run = mig.start_run(plan)
        report = mig.execute(run, plan)

    assert report.status == SchemaRunStatus.failed


def test_execute_crash_never_leaves_running(store, tmp_path):
    """Si une exception echappe au _run_loop, le run doit finir 'failed',
    jamais rester 'running'."""
    tables = [_FakeTableInfo("p", "a", "r", 10, 1)]
    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch(
             "core.schema_migrator.SchemaMigrator._migrate_one_table_with_retry",
             side_effect=RuntimeError("crash inattendu"),
         ):
        analyzer = MockAnalyzer.return_value
        analyzer.list_tables.return_value = tables
        analyzer.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        plan = SchemaMigrationPlan("p", "g", SchemaStrategy.skip_existing)
        run = mig.start_run(plan)
        report = mig.execute(run, plan)

    assert report.status == SchemaRunStatus.failed
    refreshed = store.get_run(run.id)
    assert refreshed.status == SchemaRunStatus.failed
    assert refreshed.finished_at is not None


def test_cancel_request_stops_after_current_table(store, tmp_path):
    tables = [_FakeTableInfo("p", f"t{i}", "r", 10, 1) for i in range(5)]
    details_mock = MagicMock()
    details_mock.primary_key_columns = ["id"]
    details_mock.columns = [MagicMock(column=MagicMock(name="id"))]

    def fake_mgr_run(self, plan_table, progress_cb=None):
        from core.migration_manager import MigrationReport
        # Demande cancel apres la 2e table
        if plan_table.pg_table == "t1":
            store.request_cancel(1)   # id du run
        return MigrationReport(
            migration_id=1, rows_copied=10, batches=1, duration_s=0.1,
            status="completed", last_error=None, ignored_columns=[],
        )

    with patch("core.schema_migrator.SchemaAnalyzer") as MockAnalyzer, \
         patch("core.schema_migrator.MigrationManager.run", fake_mgr_run):
        analyzer = MockAnalyzer.return_value
        analyzer.list_tables.return_value = tables
        analyzer.describe_table.return_value = details_mock
        mig = SchemaMigrator(MagicMock(), MagicMock(), store, tmp_path / "x.db")
        plan = SchemaMigrationPlan(
            pg_schema="p", ch_database="g",
            strategy=SchemaStrategy.skip_existing,
        )
        run = mig.start_run(plan)
        report = mig.execute(run, plan)

    assert report.status == SchemaRunStatus.cancelled
    # On s'attend a au plus 2 tables marquees ok (t0, t1), le reste pending
    final_tables = store.list_tables(run.id)
    ok_count = sum(1 for t in final_tables if t.status == TableMigrationStatus.ok)
    assert ok_count <= 2
