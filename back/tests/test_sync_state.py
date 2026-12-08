"""Tests du module metadata/sync_state (import_runs, watched_tables, ...)."""
from __future__ import annotations

from pathlib import Path

import pytest

from metadata.sync_state import (
    CdcStrategy,
    RunStatus,
    SyncStateStore,
    WatchStatus,
    compute_columns_hash,
)


@pytest.fixture
def store(tmp_path: Path) -> SyncStateStore:
    db = tmp_path / "test.db"
    return SyncStateStore(db)


def test_schema_created_idempotent(tmp_path: Path):
    """Appeler SyncStateStore 2 fois sur la meme base ne doit pas lever."""
    db = tmp_path / "idemp.db"
    s1 = SyncStateStore(db)
    s2 = SyncStateStore(db)
    assert s1 is not s2
    assert s1.list_watched() == []
    assert s2.list_watched() == []


def test_watched_table_crud(store: SyncStateStore):
    w = store.add_watched_table(
        pg_schema="public", pg_table="communes",
        ch_database="geocube", ch_table="communes",
        strategy=CdcStrategy.updated_at,
        key_column="updated_at",
        rows_est=12_000,
    )
    assert w.id > 0
    assert w.strategy == CdcStrategy.updated_at
    assert w.status == WatchStatus.idle

    got = store.get_watched("public", "communes")
    assert got is not None and got.id == w.id

    all_ = store.list_watched()
    assert len(all_) == 1

    store.set_watched_status(w.id, WatchStatus.changes)
    assert store.get_watched("public", "communes").status == WatchStatus.changes

    store.set_watched_cursor(w.id, "2026-12-08T10:00:00+00:00", rows_est=12_500)
    refreshed = store.get_watched("public", "communes")
    assert refreshed.cursor_value == "2026-12-08T10:00:00+00:00"
    assert refreshed.rows_est == 12_500
    assert refreshed.last_synced_at is not None

    store.remove_watched(w.id)
    assert store.get_watched("public", "communes") is None


def test_watched_table_unique_schema_table(store: SyncStateStore):
    """Pas de doublon pg_schema+pg_table ; ON CONFLICT met a jour."""
    w1 = store.add_watched_table(
        "public", "iris",
        "geocube", "iris",
        CdcStrategy.full_refresh, None, 500,
    )
    w2 = store.add_watched_table(
        "public", "iris",
        "geocube", "iris_v2",         # cible differente
        CdcStrategy.updated_at, "ts", 600,
    )
    assert w1.id == w2.id  # meme ligne, ON CONFLICT UPDATE
    all_ = store.list_watched()
    assert len(all_) == 1
    assert all_[0].ch_table == "iris_v2"
    assert all_[0].strategy == CdcStrategy.updated_at
    assert all_[0].rows_est == 600


def test_schema_snapshot_hash_deterministic():
    cols_a = [{"name": "id", "type": "int4", "nullable": False},
              {"name": "nom", "type": "text", "nullable": True}]
    cols_b = [{"name": "nom", "type": "text", "nullable": True},
              {"name": "id", "type": "int4", "nullable": False}]
    # Ordre different -> meme hash (tri interne)
    assert compute_columns_hash(cols_a) == compute_columns_hash(cols_b)
    # Changement type -> hash different
    cols_c = [{"name": "id", "type": "int8", "nullable": False},
              {"name": "nom", "type": "text", "nullable": True}]
    assert compute_columns_hash(cols_a) != compute_columns_hash(cols_c)


def test_schema_snapshot_add_and_latest(store: SyncStateStore):
    cols = [{"name": "id", "type": "int4", "nullable": False}]
    snap = store.add_schema_snapshot("public", "t", cols)
    assert snap.columns_hash == compute_columns_hash(cols)
    latest = store.latest_snapshot("public", "t")
    assert latest is not None and latest.id == snap.id


def test_sync_run_lifecycle(store: SyncStateStore):
    w = store.add_watched_table(
        "public", "t", "geocube", "t", CdcStrategy.updated_at, "ts", None,
    )
    run = store.start_sync_run(w.id)
    assert run.status == RunStatus.running
    store.finish_sync_run(
        run.id, RunStatus.ok,
        rows_inserted=1000, rows_updated=50, rows_deleted=0,
    )
    runs = store.list_sync_runs(w.id)
    assert len(runs) == 1
    assert runs[0].status == RunStatus.ok
    assert runs[0].rows_inserted == 1000
    assert runs[0].finished_at is not None


def test_sync_run_cascade_on_delete(store: SyncStateStore):
    """Supprimer la watched_table -> supprime ses sync_runs (ON DELETE CASCADE)."""
    w = store.add_watched_table("public", "t", "g", "t", CdcStrategy.updated_at, "c", None)
    store.start_sync_run(w.id)
    assert len(store.list_sync_runs(w.id)) == 1
    store.remove_watched(w.id)
    assert len(store.list_sync_runs(w.id)) == 0


def test_import_run_idempotence(store: SyncStateStore):
    sha = "a" * 64
    r1 = store.start_import(
        filename="dump.csv", file_sha256=sha, fmt="csv",
        ch_database="geocube", ch_table="dump", bytes_total=1_000_000,
    )
    assert r1.status == RunStatus.running

    # find_import retrouve bien la trace
    found = store.find_import(sha, "geocube", "dump")
    assert found is not None and found.id == r1.id

    # Meme fichier, cible differente -> accepte (on peut importer deux fois)
    r2 = store.start_import(
        "dump.csv", sha, "csv", "geocube", "dump_v2", 1_000_000,
    )
    assert r2.id != r1.id

    # Meme fichier, meme cible -> leve IntegrityError via UNIQUE
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        store.start_import("dump.csv", sha, "csv", "geocube", "dump")


def test_import_run_counters_and_finish(store: SyncStateStore):
    r = store.start_import("x.csv", "f" * 64, "csv", "db", "t", bytes_total=None)
    store.update_import_counters(r.id, rows_total=1000, rows_inserted=950, rows_rejected=50)
    store.finish_import(r.id, RunStatus.ok)
    imports = store.list_imports()
    assert len(imports) == 1
    assert imports[0].status == RunStatus.ok
    assert imports[0].rows_inserted == 950
    assert imports[0].rows_rejected == 50


def test_watched_coexists_with_migrations_table(tmp_path: Path):
    """Les nouvelles tables doivent cohabiter avec les tables existantes
    (migrations, migration_batches) sans conflit."""
    db = tmp_path / "shared.db"
    import sqlite3
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE migrations (id INTEGER PRIMARY KEY); "
        "CREATE TABLE migration_batches (id INTEGER PRIMARY KEY);"
    )
    conn.close()
    # Instancier SyncStateStore ne doit pas lever
    s = SyncStateStore(db)
    s.add_watched_table("p", "t", "d", "t", CdcStrategy.updated_at, None, None)
    # Les 2 tables historiques restent intactes
    conn = sqlite3.connect(db)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert {"migrations", "migration_batches",
            "watched_tables", "schema_snapshots", "sync_runs", "import_runs"} <= tables
    conn.close()
