"""Etat de migration persistant sur SQLite.

Permet la reprise apres interruption : chaque table en cours est tracee
avec son offset courant, le nombre de lignes copiees et son statut. Les
mises a jour se font a la fin de chaque lot (pas par ligne) pour limiter
la pression I/O.

Deux tables :
- migrations : une ligne par (table source, table cible) migrees
- migration_batches : journal des lots traites, pour audit

Rien de sensible n'est stocke ici : aucun mot de passe, aucune donnee
metier. Uniquement des compteurs et timestamps.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Iterator


class MigrationStatus(str, Enum):
    pending = "pending"
    running = "running"
    paused = "paused"
    completed = "completed"
    failed = "failed"


@dataclass
class MigrationRecord:
    id: int
    pg_schema: str
    pg_table: str
    ch_database: str
    ch_table: str
    total_rows: int | None
    rows_copied: int
    last_offset: int
    batch_size: int
    status: MigrationStatus
    started_at: str | None
    finished_at: str | None
    last_error: str | None
    checkpoint_key: str | None  # valeur de la derniere ligne traitee (clé stable)
    order_by: str | None        # colonne utilisee pour l'ordre + checkpoint


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS migrations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    pg_schema       TEXT NOT NULL,
    pg_table        TEXT NOT NULL,
    ch_database     TEXT NOT NULL,
    ch_table        TEXT NOT NULL,
    total_rows      INTEGER,
    rows_copied     INTEGER NOT NULL DEFAULT 0,
    last_offset     INTEGER NOT NULL DEFAULT 0,
    batch_size      INTEGER NOT NULL,
    status          TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    last_error      TEXT,
    checkpoint_key  TEXT,
    order_by        TEXT,
    UNIQUE(pg_schema, pg_table, ch_database, ch_table)
);

CREATE TABLE IF NOT EXISTS migration_batches (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    migration_id    INTEGER NOT NULL REFERENCES migrations(id) ON DELETE CASCADE,
    batch_index     INTEGER NOT NULL,
    rows_in_batch   INTEGER NOT NULL,
    started_at      TEXT NOT NULL,
    finished_at     TEXT NOT NULL,
    duration_ms     INTEGER NOT NULL,
    ok              INTEGER NOT NULL,
    error           TEXT
);

CREATE INDEX IF NOT EXISTS idx_batches_migration ON migration_batches(migration_id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MigrationStateStore:
    """Facade minimaliste sur SQLite."""

    def __init__(self, db_path: Path) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA_SQL)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    def get_or_create(
        self,
        pg_schema: str,
        pg_table: str,
        ch_database: str,
        ch_table: str,
        batch_size: int,
        order_by: str | None,
        total_rows: int | None,
    ) -> MigrationRecord:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM migrations WHERE pg_schema=? AND pg_table=? "
                "AND ch_database=? AND ch_table=?",
                (pg_schema, pg_table, ch_database, ch_table),
            ).fetchone()
            if row is None:
                cur = conn.execute(
                    "INSERT INTO migrations "
                    "(pg_schema, pg_table, ch_database, ch_table, total_rows, "
                    " batch_size, status, order_by) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        pg_schema, pg_table, ch_database, ch_table,
                        total_rows, batch_size, MigrationStatus.pending.value,
                        order_by,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM migrations WHERE id=?", (cur.lastrowid,)
                ).fetchone()
            return self._to_record(row)

    def mark_started(self, migration_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE migrations SET status=?, started_at=COALESCE(started_at, ?), "
                "last_error=NULL WHERE id=?",
                (MigrationStatus.running.value, _now(), migration_id),
            )

    def record_batch(
        self,
        migration_id: int,
        batch_index: int,
        rows_in_batch: int,
        new_offset: int,
        rows_copied_total: int,
        checkpoint_key: str | None,
        started_at: str,
        duration_ms: int,
        ok: bool,
        error: str | None = None,
    ) -> None:
        finished = _now()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO migration_batches "
                "(migration_id, batch_index, rows_in_batch, started_at, "
                " finished_at, duration_ms, ok, error) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    migration_id, batch_index, rows_in_batch, started_at,
                    finished, duration_ms, 1 if ok else 0, error,
                ),
            )
            if ok:
                conn.execute(
                    "UPDATE migrations SET last_offset=?, rows_copied=?, "
                    "checkpoint_key=COALESCE(?, checkpoint_key) WHERE id=?",
                    (new_offset, rows_copied_total, checkpoint_key, migration_id),
                )

    def mark_finished(self, migration_id: int, success: bool, error: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE migrations SET status=?, finished_at=?, last_error=? WHERE id=?",
                (
                    (MigrationStatus.completed if success else MigrationStatus.failed).value,
                    _now(),
                    error,
                    migration_id,
                ),
            )

    def mark_paused(self, migration_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE migrations SET status=? WHERE id=?",
                (MigrationStatus.paused.value, migration_id),
            )

    def get(self, migration_id: int) -> MigrationRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM migrations WHERE id=?", (migration_id,)).fetchone()
            return self._to_record(row) if row else None

    def list_all(self) -> list[MigrationRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM migrations ORDER BY started_at DESC NULLS LAST, id DESC"
            ).fetchall()
            return [self._to_record(r) for r in rows]

    def list_batches(self, migration_id: int, limit: int = 100) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM migration_batches WHERE migration_id=? "
                "ORDER BY batch_index DESC LIMIT ?",
                (migration_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def reset(self, migration_id: int) -> None:
        """Remet a zero une migration (sans supprimer son historique de lots)."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE migrations SET rows_copied=0, last_offset=0, "
                "checkpoint_key=NULL, status=?, started_at=NULL, finished_at=NULL, "
                "last_error=NULL WHERE id=?",
                (MigrationStatus.pending.value, migration_id),
            )

    @staticmethod
    def _to_record(row: sqlite3.Row) -> MigrationRecord:
        return MigrationRecord(
            id=row["id"],
            pg_schema=row["pg_schema"],
            pg_table=row["pg_table"],
            ch_database=row["ch_database"],
            ch_table=row["ch_table"],
            total_rows=row["total_rows"],
            rows_copied=row["rows_copied"],
            last_offset=row["last_offset"],
            batch_size=row["batch_size"],
            status=MigrationStatus(row["status"]),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            last_error=row["last_error"],
            checkpoint_key=row["checkpoint_key"],
            order_by=row["order_by"],
        )
