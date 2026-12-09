"""Etat persistant pour l'import de fichiers et la synchronisation CDC.

Complement de `metadata/migration_state.py` (qui ne gere que les migrations
initiales). Ce module ajoute 4 tables SQLite dans la meme base :

- watched_tables   : tables PG sous surveillance (CDC pull)
- schema_snapshots : snapshots DDL successifs d'une table (detection de
                     changement structurel : ADD/DROP/ALTER COLUMN)
- sync_runs        : journal d'executions de synchronisation
- import_runs      : journal d'imports de fichiers (CSV/JSON/XLSX)

Securite :
- Aucun contenu de donnees, aucun mot de passe, aucune URL avec credentials
- Uniquement des compteurs, timestamps, hashes et identifiants techniques
- Les hashes servent a l'idempotence (empeche de re-importer deux fois le
  meme fichier vers la meme cible)

Les enums Python utilises cote UI/manager sont des str : ils vont
directement en SQLite et restent lisibles si on ouvre la base avec
DBeaver ou `sqlite3 metadata/migration.db`.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterator


# ---------- enums ----------

class CdcStrategy(str, Enum):
    updated_at = "updated_at"           # colonne monotone (timestamp/int)
    full_refresh = "full_refresh"       # TRUNCATE + reload (petites tables)
    structural_only = "structural_only" # pas de ligne, seulement DDL


class WatchStatus(str, Enum):
    idle = "idle"
    checking = "checking"
    changes = "changes"       # changements detectes, synchro requise
    syncing = "syncing"
    error = "error"


class RunStatus(str, Enum):
    """Statuts generiques pour sync_runs ET import_runs.

    - running                : operation en cours
    - ok (legacy)            : alias de 'completed' pour compat ascendante
    - completed              : 100% succes (lignes ou tables)
    - completed_with_errors  : au moins 1 succes + au moins 1 echec
    - failed                 : 0 succes (erreur infra ou tout rejete)
    - cancelled              : annule par l'utilisateur
    """
    running = "running"
    ok = "ok"
    completed = "completed"
    completed_with_errors = "completed_with_errors"
    failed = "failed"
    cancelled = "cancelled"


# ---------- dataclasses ----------

@dataclass
class WatchedTable:
    id: int
    pg_schema: str
    pg_table: str
    ch_database: str
    ch_table: str
    strategy: CdcStrategy
    key_column: str | None
    cursor_value: str | None
    rows_est: int | None
    last_checked_at: str | None
    last_synced_at: str | None
    status: WatchStatus


@dataclass
class SchemaSnapshot:
    id: int
    pg_schema: str
    pg_table: str
    captured_at: str
    columns_hash: str
    columns_json: str


@dataclass
class SyncRun:
    id: int
    watched_id: int
    started_at: str
    finished_at: str | None
    rows_inserted: int
    rows_updated: int
    rows_deleted: int
    status: RunStatus
    error: str | None


@dataclass
class ImportRun:
    id: int
    filename: str
    file_sha256: str
    format: str
    bytes_total: int | None
    rows_total: int | None
    rows_inserted: int
    rows_rejected: int
    ch_database: str
    ch_table: str
    started_at: str
    finished_at: str | None
    status: RunStatus
    error: str | None


# ---------- schema SQL ----------

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS watched_tables (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    pg_schema       TEXT NOT NULL,
    pg_table        TEXT NOT NULL,
    ch_database     TEXT NOT NULL,
    ch_table        TEXT NOT NULL,
    strategy        TEXT NOT NULL,
    key_column      TEXT,
    cursor_value    TEXT,
    rows_est        INTEGER,
    last_checked_at TEXT,
    last_synced_at  TEXT,
    status          TEXT NOT NULL DEFAULT 'idle',
    UNIQUE(pg_schema, pg_table)
);

CREATE TABLE IF NOT EXISTS schema_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    pg_schema       TEXT NOT NULL,
    pg_table        TEXT NOT NULL,
    captured_at     TEXT NOT NULL,
    columns_hash    TEXT NOT NULL,
    columns_json    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_table
    ON schema_snapshots(pg_schema, pg_table, captured_at DESC);

CREATE TABLE IF NOT EXISTS sync_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    watched_id      INTEGER NOT NULL REFERENCES watched_tables(id) ON DELETE CASCADE,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    rows_inserted   INTEGER NOT NULL DEFAULT 0,
    rows_updated    INTEGER NOT NULL DEFAULT 0,
    rows_deleted    INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL,
    error           TEXT
);

CREATE INDEX IF NOT EXISTS idx_sync_watched
    ON sync_runs(watched_id, started_at DESC);

CREATE TABLE IF NOT EXISTS import_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    filename        TEXT NOT NULL,
    file_sha256     TEXT NOT NULL,
    format          TEXT NOT NULL,
    bytes_total     INTEGER,
    rows_total      INTEGER,
    rows_inserted   INTEGER NOT NULL DEFAULT 0,
    rows_rejected   INTEGER NOT NULL DEFAULT 0,
    ch_database     TEXT NOT NULL,
    ch_table        TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL,
    error           TEXT,
    UNIQUE(file_sha256, ch_database, ch_table)
);
"""


# ---------- helpers ----------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def compute_columns_hash(columns: list[dict]) -> str:
    """Hash stable d'un snapshot DDL. `columns` : list[{name, type, nullable}]."""
    # Tri par nom pour un hash deterministe quel que soit l'ordre de retour PG.
    normalized = sorted(
        [
            {
                "name": c["name"],
                "type": c["type"],
                "nullable": bool(c.get("nullable", True)),
            }
            for c in columns
        ],
        key=lambda c: c["name"],
    )
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------- store ----------

class SyncStateStore:
    """Facade SQLite pour les 4 tables CDC + imports.

    Partage la meme base que MigrationStateStore (metadata/migration.db).
    Les tables sont creees a l'ouverture : zero risque de conflit avec
    les tables `migrations` / `migration_batches` deja presentes.
    """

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

    # ---------- watched_tables ----------

    def add_watched_table(
        self,
        pg_schema: str,
        pg_table: str,
        ch_database: str,
        ch_table: str,
        strategy: CdcStrategy,
        key_column: str | None = None,
        rows_est: int | None = None,
    ) -> WatchedTable:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO watched_tables "
                "(pg_schema, pg_table, ch_database, ch_table, strategy, "
                " key_column, rows_est, status) "
                "VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(pg_schema, pg_table) DO UPDATE SET "
                "  ch_database=excluded.ch_database, "
                "  ch_table=excluded.ch_table, "
                "  strategy=excluded.strategy, "
                "  key_column=excluded.key_column, "
                "  rows_est=excluded.rows_est",
                (pg_schema, pg_table, ch_database, ch_table,
                 strategy.value, key_column, rows_est, WatchStatus.idle.value),
            )
            return self.get_watched(pg_schema, pg_table)  # type: ignore[return-value]

    def get_watched(self, pg_schema: str, pg_table: str) -> WatchedTable | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM watched_tables WHERE pg_schema=? AND pg_table=?",
                (pg_schema, pg_table),
            ).fetchone()
            return _to_watched(row) if row else None

    def list_watched(self) -> list[WatchedTable]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM watched_tables ORDER BY pg_schema, pg_table"
            ).fetchall()
            return [_to_watched(r) for r in rows]

    def remove_watched(self, watched_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM watched_tables WHERE id=?", (watched_id,))

    def set_watched_status(self, watched_id: int, status: WatchStatus) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE watched_tables SET status=?, last_checked_at=? WHERE id=?",
                (status.value, _now_iso(), watched_id),
            )

    def set_watched_cursor(
        self, watched_id: int, cursor_value: str, rows_est: int | None = None,
    ) -> None:
        with self._connect() as conn:
            if rows_est is not None:
                conn.execute(
                    "UPDATE watched_tables SET cursor_value=?, rows_est=?, "
                    "last_synced_at=? WHERE id=?",
                    (cursor_value, rows_est, _now_iso(), watched_id),
                )
            else:
                conn.execute(
                    "UPDATE watched_tables SET cursor_value=?, last_synced_at=? "
                    "WHERE id=?",
                    (cursor_value, _now_iso(), watched_id),
                )

    # ---------- schema_snapshots ----------

    def add_schema_snapshot(
        self, pg_schema: str, pg_table: str, columns: list[dict],
    ) -> SchemaSnapshot:
        columns_hash = compute_columns_hash(columns)
        columns_json = json.dumps(columns, sort_keys=True, ensure_ascii=False)
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO schema_snapshots "
                "(pg_schema, pg_table, captured_at, columns_hash, columns_json) "
                "VALUES (?,?,?,?,?)",
                (pg_schema, pg_table, _now_iso(), columns_hash, columns_json),
            )
            row = conn.execute(
                "SELECT * FROM schema_snapshots WHERE id=?", (cur.lastrowid,),
            ).fetchone()
            return _to_snapshot(row)

    def latest_snapshot(
        self, pg_schema: str, pg_table: str,
    ) -> SchemaSnapshot | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM schema_snapshots "
                "WHERE pg_schema=? AND pg_table=? "
                "ORDER BY captured_at DESC LIMIT 1",
                (pg_schema, pg_table),
            ).fetchone()
            return _to_snapshot(row) if row else None

    # ---------- sync_runs ----------

    def start_sync_run(self, watched_id: int) -> SyncRun:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO sync_runs (watched_id, started_at, status) "
                "VALUES (?, ?, ?)",
                (watched_id, _now_iso(), RunStatus.running.value),
            )
            row = conn.execute(
                "SELECT * FROM sync_runs WHERE id=?", (cur.lastrowid,),
            ).fetchone()
            return _to_sync_run(row)

    def finish_sync_run(
        self, run_id: int, status: RunStatus,
        rows_inserted: int = 0, rows_updated: int = 0,
        rows_deleted: int = 0, error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE sync_runs SET finished_at=?, status=?, "
                "rows_inserted=?, rows_updated=?, rows_deleted=?, error=? "
                "WHERE id=?",
                (_now_iso(), status.value, rows_inserted, rows_updated,
                 rows_deleted, error, run_id),
            )

    def list_sync_runs(self, watched_id: int, limit: int = 50) -> list[SyncRun]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_runs WHERE watched_id=? "
                "ORDER BY started_at DESC LIMIT ?",
                (watched_id, limit),
            ).fetchall()
            return [_to_sync_run(r) for r in rows]

    # ---------- import_runs ----------

    def find_import(
        self, file_sha256: str, ch_database: str, ch_table: str,
    ) -> ImportRun | None:
        """Idempotence : retrouve un import precedent du meme fichier/cible."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM import_runs "
                "WHERE file_sha256=? AND ch_database=? AND ch_table=?",
                (file_sha256, ch_database, ch_table),
            ).fetchone()
            return _to_import_run(row) if row else None

    def start_import(
        self, filename: str, file_sha256: str, fmt: str,
        ch_database: str, ch_table: str,
        bytes_total: int | None = None,
    ) -> ImportRun:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO import_runs "
                "(filename, file_sha256, format, bytes_total, "
                " ch_database, ch_table, started_at, status) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (filename, file_sha256, fmt, bytes_total,
                 ch_database, ch_table, _now_iso(), RunStatus.running.value),
            )
            row = conn.execute(
                "SELECT * FROM import_runs WHERE id=?", (cur.lastrowid,),
            ).fetchone()
            return _to_import_run(row)

    def update_import_counters(
        self, import_id: int, rows_total: int | None = None,
        rows_inserted: int | None = None, rows_rejected: int | None = None,
    ) -> None:
        sets = []
        vals: list[Any] = []
        if rows_total is not None:
            sets.append("rows_total=?"); vals.append(rows_total)
        if rows_inserted is not None:
            sets.append("rows_inserted=?"); vals.append(rows_inserted)
        if rows_rejected is not None:
            sets.append("rows_rejected=?"); vals.append(rows_rejected)
        if not sets:
            return
        vals.append(import_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE import_runs SET {', '.join(sets)} WHERE id=?", vals,
            )

    def finish_import(
        self, import_id: int, status: RunStatus, error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE import_runs SET finished_at=?, status=?, error=? WHERE id=?",
                (_now_iso(), status.value, error, import_id),
            )

    def list_imports(self, limit: int = 100) -> list[ImportRun]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM import_runs ORDER BY started_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [_to_import_run(r) for r in rows]


# ---------- converters ----------

def _to_watched(row: sqlite3.Row) -> WatchedTable:
    return WatchedTable(
        id=row["id"],
        pg_schema=row["pg_schema"],
        pg_table=row["pg_table"],
        ch_database=row["ch_database"],
        ch_table=row["ch_table"],
        strategy=CdcStrategy(row["strategy"]),
        key_column=row["key_column"],
        cursor_value=row["cursor_value"],
        rows_est=row["rows_est"],
        last_checked_at=row["last_checked_at"],
        last_synced_at=row["last_synced_at"],
        status=WatchStatus(row["status"]),
    )


def _to_snapshot(row: sqlite3.Row) -> SchemaSnapshot:
    return SchemaSnapshot(
        id=row["id"],
        pg_schema=row["pg_schema"],
        pg_table=row["pg_table"],
        captured_at=row["captured_at"],
        columns_hash=row["columns_hash"],
        columns_json=row["columns_json"],
    )


def _to_sync_run(row: sqlite3.Row) -> SyncRun:
    return SyncRun(
        id=row["id"],
        watched_id=row["watched_id"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        rows_inserted=row["rows_inserted"],
        rows_updated=row["rows_updated"],
        rows_deleted=row["rows_deleted"],
        status=RunStatus(row["status"]),
        error=row["error"],
    )


def _to_import_run(row: sqlite3.Row) -> ImportRun:
    return ImportRun(
        id=row["id"],
        filename=row["filename"],
        file_sha256=row["file_sha256"],
        format=row["format"],
        bytes_total=row["bytes_total"],
        rows_total=row["rows_total"],
        rows_inserted=row["rows_inserted"],
        rows_rejected=row["rows_rejected"],
        ch_database=row["ch_database"],
        ch_table=row["ch_table"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        status=RunStatus(row["status"]),
        error=row["error"],
    )
