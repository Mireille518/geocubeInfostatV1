"""Etat persistant pour les migrations de schema entier PG -> CH.

Partage le fichier metadata/migration.db avec migration_state et sync_state.
Deux tables :

- schema_runs       : une entree par migration de schema (header global)
- schema_run_tables : detail par table pour le run (statut, lignes, erreur)

Design : les tables s'articulent avec MigrationStateStore.migrations via
`migration_id` (FK souple, pas de contrainte stricte pour permettre la
migration via MigrationManager existant sans couplage).
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterator


class SchemaRunStatus(str, Enum):
    """Statuts d'un schema_run, enrichis pour distinguer les cas pratiques.

    - pending  : run cree, attend lancement (actuellement pas utilise, reserve).
    - running  : thread actif, heartbeat recent.
    - completed              : 100% des tables OK.
    - completed_with_errors  : au moins 1 ok ET au moins 1 failed.
    - failed   : 0 table OK (echec global ou toutes les tables ont echoue).
    - cancelled: annule par l'utilisateur via cancel_requested.
    - paused   : interrompu (session morte, cleanup au boot sur heartbeat stale).

    L'ancienne valeur `ok` reste reconnue en lecture pour compatibilite ; les
    nouveaux runs utilisent `completed` ou `completed_with_errors`.
    """
    pending = "pending"
    running = "running"
    completed = "completed"
    completed_with_errors = "completed_with_errors"
    ok = "ok"              # legacy, mappe vers completed en lecture
    failed = "failed"
    cancelled = "cancelled"
    paused = "paused"


class TableMigrationStatus(str, Enum):
    pending = "pending"
    running = "running"
    ok = "ok"
    failed = "failed"
    skipped = "skipped"
    interrupted = "interrupted"


class SchemaStrategy(str, Enum):
    """Que faire si la table CH existe deja."""
    skip_existing = "skip_existing"
    truncate = "truncate"
    append = "append"


@dataclass
class SchemaRun:
    id: int
    pg_schema: str
    ch_database: str
    strategy: SchemaStrategy
    started_at: str
    finished_at: str | None
    tables_total: int | None
    tables_ok: int
    tables_failed: int
    tables_skipped: int
    rows_total: int
    bytes_total: int
    status: SchemaRunStatus
    cancel_requested: bool
    heartbeat_at: str | None
    error: str | None


@dataclass
class SchemaRunTable:
    id: int
    schema_run_id: int
    pg_schema: str
    pg_table: str
    ch_database: str
    ch_table: str
    status: TableMigrationStatus
    rows_est: int | None
    rows_copied: int
    bytes_est: int | None
    migration_id: int | None
    started_at: str | None
    finished_at: str | None
    error: str | None


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    pg_schema         TEXT NOT NULL,
    ch_database       TEXT NOT NULL,
    strategy          TEXT NOT NULL,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    tables_total      INTEGER,
    tables_ok         INTEGER NOT NULL DEFAULT 0,
    tables_failed     INTEGER NOT NULL DEFAULT 0,
    tables_skipped    INTEGER NOT NULL DEFAULT 0,
    rows_total        INTEGER NOT NULL DEFAULT 0,
    bytes_total       INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL,
    cancel_requested  INTEGER NOT NULL DEFAULT 0,
    heartbeat_at      TEXT,
    error             TEXT
);

-- Migration douce : ajout de heartbeat_at sur bases existantes (ignore si deja la)
-- (ALTER TABLE IF NOT EXISTS n'existe pas en SQLite, on utilise un try/except
--  au niveau Python dans SchemaRunStore.__init__)

CREATE INDEX IF NOT EXISTS idx_schema_runs_status
    ON schema_runs(status, started_at DESC);

CREATE TABLE IF NOT EXISTS schema_run_tables (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    schema_run_id   INTEGER NOT NULL REFERENCES schema_runs(id) ON DELETE CASCADE,
    pg_schema       TEXT NOT NULL,
    pg_table        TEXT NOT NULL,
    ch_database     TEXT NOT NULL,
    ch_table        TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    rows_est        INTEGER,
    rows_copied     INTEGER NOT NULL DEFAULT 0,
    bytes_est       INTEGER,
    migration_id    INTEGER,
    started_at      TEXT,
    finished_at     TEXT,
    error           TEXT,
    UNIQUE(schema_run_id, pg_schema, pg_table)
);

CREATE INDEX IF NOT EXISTS idx_schema_run_tables_status
    ON schema_run_tables(schema_run_id, status);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SchemaRunStore:
    """Facade SQLite pour schema_runs + schema_run_tables."""

    def __init__(self, db_path: Path) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            # Migration douce : ajoute heartbeat_at si absent (base ancienne).
            try:
                conn.execute("ALTER TABLE schema_runs ADD COLUMN heartbeat_at TEXT")
            except sqlite3.OperationalError:
                pass  # colonne deja presente

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    # ---------- schema_runs ----------

    def create_run(
        self, pg_schema: str, ch_database: str, strategy: SchemaStrategy,
        tables_total: int | None = None,
    ) -> SchemaRun:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO schema_runs (pg_schema, ch_database, strategy, "
                "started_at, tables_total, status) VALUES (?,?,?,?,?,?)",
                (pg_schema, ch_database, strategy.value, _now_iso(),
                 tables_total, SchemaRunStatus.running.value),
            )
            row = conn.execute(
                "SELECT * FROM schema_runs WHERE id=?", (cur.lastrowid,),
            ).fetchone()
            return _to_run(row)

    def get_run(self, run_id: int) -> SchemaRun | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM schema_runs WHERE id=?", (run_id,),
            ).fetchone()
            return _to_run(row) if row else None

    def list_runs(self, limit: int = 50) -> list[SchemaRun]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM schema_runs ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [_to_run(r) for r in rows]

    def finish_run(
        self, run_id: int, status: SchemaRunStatus, error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE schema_runs SET finished_at=?, status=?, error=? WHERE id=?",
                (_now_iso(), status.value, error, run_id),
            )

    def request_cancel(self, run_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE schema_runs SET cancel_requested=1 WHERE id=?", (run_id,),
            )

    def cancel_requested(self, run_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT cancel_requested FROM schema_runs WHERE id=?", (run_id,),
            ).fetchone()
            return bool(row["cancel_requested"]) if row else False

    def heartbeat(self, run_id: int) -> None:
        """Marqueur ecrit par le thread actif pour signaler qu'il est vivant.

        Appele toutes les ~60s depuis `_run_loop`. Sert au cleanup : au
        prochain demarrage de la page, les runs 'running' sans heartbeat
        recent sont consideres morts et passes a 'paused'.
        """
        with self._connect() as conn:
            conn.execute(
                "UPDATE schema_runs SET heartbeat_at=? WHERE id=?",
                (_now_iso(), run_id),
            )

    def mark_stale_runs_paused(self, threshold_seconds: int = 180) -> list[int]:
        """Passe en 'paused' les runs 'running' sans heartbeat depuis plus de
        threshold_seconds.

        Retourne la liste des ids des runs reconcilies, pour que l'UI puisse
        afficher un message explicatif.
        """
        from datetime import timedelta
        cutoff = (datetime.now(timezone.utc)
                  - timedelta(seconds=threshold_seconds)).isoformat(timespec="seconds")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM schema_runs WHERE status=? "
                "AND (heartbeat_at IS NULL OR heartbeat_at < ?)",
                (SchemaRunStatus.running.value, cutoff),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"UPDATE schema_runs SET status=?, finished_at=?, "
                    f"error=COALESCE(error, 'Run reconcilie : heartbeat stale.') "
                    f"WHERE id IN ({placeholders})",
                    (SchemaRunStatus.paused.value, _now_iso(), *ids),
                )
            return ids

    def refresh_counters(self, run_id: int) -> None:
        """Recalcule tables_ok / tables_failed / tables_skipped / rows_total
        depuis schema_run_tables."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE schema_runs SET
                  tables_ok = (SELECT COUNT(*) FROM schema_run_tables
                               WHERE schema_run_id=? AND status='ok'),
                  tables_failed = (SELECT COUNT(*) FROM schema_run_tables
                                   WHERE schema_run_id=? AND status='failed'),
                  tables_skipped = (SELECT COUNT(*) FROM schema_run_tables
                                    WHERE schema_run_id=? AND status='skipped'),
                  rows_total = (SELECT COALESCE(SUM(rows_copied),0)
                                FROM schema_run_tables WHERE schema_run_id=?)
                WHERE id=?
                """,
                (run_id, run_id, run_id, run_id, run_id),
            )

    # ---------- schema_run_tables ----------

    def add_table(
        self, schema_run_id: int, pg_schema: str, pg_table: str,
        ch_database: str, ch_table: str,
        rows_est: int | None = None, bytes_est: int | None = None,
    ) -> SchemaRunTable:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO schema_run_tables (schema_run_id, pg_schema, pg_table, "
                "ch_database, ch_table, status, rows_est, bytes_est) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (schema_run_id, pg_schema, pg_table, ch_database, ch_table,
                 TableMigrationStatus.pending.value, rows_est, bytes_est),
            )
            row = conn.execute(
                "SELECT * FROM schema_run_tables WHERE id=?", (cur.lastrowid,),
            ).fetchone()
            return _to_run_table(row)

    def list_tables(
        self, schema_run_id: int, status_in: tuple[str, ...] | None = None,
    ) -> list[SchemaRunTable]:
        with self._connect() as conn:
            if status_in:
                placeholders = ",".join(["?"] * len(status_in))
                rows = conn.execute(
                    f"SELECT * FROM schema_run_tables WHERE schema_run_id=? "
                    f"AND status IN ({placeholders}) ORDER BY id",
                    (schema_run_id, *status_in),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM schema_run_tables WHERE schema_run_id=? "
                    "ORDER BY id",
                    (schema_run_id,),
                ).fetchall()
            return [_to_run_table(r) for r in rows]

    def mark_table_running(self, table_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE schema_run_tables SET status=?, started_at=? WHERE id=?",
                (TableMigrationStatus.running.value, _now_iso(), table_id),
            )

    def mark_table_done(
        self, table_id: int, status: TableMigrationStatus,
        rows_copied: int = 0, migration_id: int | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE schema_run_tables SET status=?, finished_at=?, "
                "rows_copied=?, migration_id=COALESCE(?, migration_id), "
                "error=? WHERE id=?",
                (status.value, _now_iso(), rows_copied, migration_id,
                 error, table_id),
            )


# ---------- converters ----------

def _to_run(row: sqlite3.Row) -> SchemaRun:
    # Tolere l'absence de heartbeat_at (bases anciennes).
    try:
        heartbeat = row["heartbeat_at"]
    except (IndexError, KeyError):
        heartbeat = None
    return SchemaRun(
        id=row["id"],
        pg_schema=row["pg_schema"],
        ch_database=row["ch_database"],
        strategy=SchemaStrategy(row["strategy"]),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        tables_total=row["tables_total"],
        tables_ok=row["tables_ok"],
        tables_failed=row["tables_failed"],
        tables_skipped=row["tables_skipped"],
        rows_total=row["rows_total"],
        bytes_total=row["bytes_total"],
        status=SchemaRunStatus(row["status"]),
        cancel_requested=bool(row["cancel_requested"]),
        heartbeat_at=heartbeat,
        error=row["error"],
    )


def _to_run_table(row: sqlite3.Row) -> SchemaRunTable:
    return SchemaRunTable(
        id=row["id"],
        schema_run_id=row["schema_run_id"],
        pg_schema=row["pg_schema"],
        pg_table=row["pg_table"],
        ch_database=row["ch_database"],
        ch_table=row["ch_table"],
        status=TableMigrationStatus(row["status"]),
        rows_est=row["rows_est"],
        rows_copied=row["rows_copied"],
        bytes_est=row["bytes_est"],
        migration_id=row["migration_id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        error=row["error"],
    )
