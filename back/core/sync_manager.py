"""Orchestration des synchronisations PostgreSQL -> ClickHouse.

Deux chemins :

- `run_incremental(watched)` : pour les tables surveillees avec
  UpdatedAtStrategy. Lit PG par lots WHERE key_column > cursor_value,
  insere dans CH via ReplacingMergeTree (les UPDATE ecrasent lors
  d'OPTIMIZE FINAL). Reprise automatique via cursor_value persistant.

- `run_full_refresh(watched, confirmation_token)` : pour les tables
  surveillees avec FullRefreshStrategy. TRUNCATE + reload complet.
  Requiert un confirmation_token explicite pour empecher les relances
  accidentelles.

Toutes les operations ecrivent dans sync_runs (metadata/sync_state) :
lignes inserees/mises a jour, duree, erreur eventuelle. En cas de
failure, le cursor_value reste a sa derniere valeur stable (reprise).

Aucune modification cote PG (lecture seule).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from psycopg import sql

from config.logging import get_logger
from core.clickhouse_connector import ClickHouseClient
from core.loader import ClickHouseLoader
from core.postgres_connector import PostgresConnector
from metadata.sync_state import (
    RunStatus,
    SyncRun,
    SyncStateStore,
    WatchedTable,
    WatchStatus,
)

logger = get_logger(__name__)

# Garde-fou : refuse toute synchro de plus de N lignes sans override explicite.
HARD_SYNC_MAX_ROWS = 10_000_000


@dataclass
class SyncReport:
    """Resultat visible de run_incremental / run_full_refresh."""
    run_id: int
    rows_inserted: int
    rows_updated: int       # UPDATE detecte par ReplacingMergeTree (apres OPTIMIZE)
    rows_deleted: int       # toujours 0 sauf en full_refresh
    status: RunStatus
    error: str | None


ProgressCb = Callable[[int, int], None]
"""(rows_processed_cumul, batches_done) — appele apres chaque lot."""


class SyncManager:
    """Point d'entree unique pour piloter une synchronisation."""

    def __init__(
        self,
        pg: PostgresConnector,
        ch: ClickHouseClient,
        store: SyncStateStore,
    ) -> None:
        self._pg = pg
        self._ch = ch
        self._store = store
        self._loader = ClickHouseLoader(ch)

    # ---------- public ----------

    def run_incremental(
        self,
        watched: WatchedTable,
        batch_size: int = 10_000,
        max_rows: int = HARD_SYNC_MAX_ROWS,
        progress_cb: ProgressCb | None = None,
    ) -> SyncReport:
        """Lit PG WHERE key_column > cursor_value, insere dans CH.

        Reprise automatique : cursor_value stocke en SQLite apres chaque lot.
        """
        if watched.key_column is None:
            raise ValueError("Synchronisation incrementale : key_column requis.")
        if batch_size <= 0 or batch_size > 500_000:
            raise ValueError("batch_size doit etre entre 1 et 500 000.")
        if max_rows <= 0 or max_rows > HARD_SYNC_MAX_ROWS:
            raise ValueError(f"max_rows doit etre entre 1 et {HARD_SYNC_MAX_ROWS:_}.")

        run = self._store.start_sync_run(watched.id)
        self._store.set_watched_status(watched.id, WatchStatus.syncing)
        self._loader.ensure_database(watched.ch_database)

        try:
            total_inserted = self._loop_incremental(
                watched, batch_size, max_rows, run, progress_cb,
            )
            self._store.set_watched_status(watched.id, WatchStatus.idle)
            self._store.finish_sync_run(
                run.id, RunStatus.ok, rows_inserted=total_inserted,
            )
            return SyncReport(
                run_id=run.id,
                rows_inserted=total_inserted,
                rows_updated=0,  # ReplacingMergeTree : les updates apparaissent apres OPTIMIZE FINAL
                rows_deleted=0,
                status=RunStatus.ok,
                error=None,
            )
        except Exception as exc:
            logger.exception("sync_incremental_failed", watched_id=watched.id)
            self._store.set_watched_status(watched.id, WatchStatus.error)
            self._store.finish_sync_run(
                run.id, RunStatus.failed, error=str(exc)[:500],
            )
            return SyncReport(
                run_id=run.id,
                rows_inserted=0, rows_updated=0, rows_deleted=0,
                status=RunStatus.failed, error=str(exc)[:500],
            )

    def run_full_refresh(
        self,
        watched: WatchedTable,
        confirmation_token: str,
        batch_size: int = 10_000,
        progress_cb: ProgressCb | None = None,
    ) -> SyncReport:
        """TRUNCATE CH + reload complet. **Destructif cote CH uniquement**.

        `confirmation_token` doit valoir exactement le nom de la table source
        (ex. "public.communes") pour empecher les relances accidentelles.
        """
        expected = f"{watched.pg_schema}.{watched.pg_table}"
        if confirmation_token != expected:
            raise PermissionError(
                f"Confirmation invalide. Attendu : '{expected}'. "
                f"Recu : '{confirmation_token}'."
            )

        run = self._store.start_sync_run(watched.id)
        self._store.set_watched_status(watched.id, WatchStatus.syncing)

        try:
            # TRUNCATE uniquement cote CIBLE (CH), jamais source.
            self._loader.ensure_database(watched.ch_database)
            self._loader.truncate_table(watched.ch_database, watched.ch_table)

            total_inserted = self._loop_full(watched, batch_size, run, progress_cb)
            self._store.set_watched_cursor(
                watched.id, f"count={total_inserted}", rows_est=total_inserted,
            )
            self._store.set_watched_status(watched.id, WatchStatus.idle)
            self._store.finish_sync_run(
                run.id, RunStatus.ok,
                rows_inserted=total_inserted, rows_deleted=0,
            )
            return SyncReport(
                run_id=run.id, rows_inserted=total_inserted,
                rows_updated=0, rows_deleted=0,
                status=RunStatus.ok, error=None,
            )
        except Exception as exc:
            logger.exception("sync_full_refresh_failed", watched_id=watched.id)
            self._store.set_watched_status(watched.id, WatchStatus.error)
            self._store.finish_sync_run(
                run.id, RunStatus.failed, error=str(exc)[:500],
            )
            return SyncReport(
                run_id=run.id, rows_inserted=0,
                rows_updated=0, rows_deleted=0,
                status=RunStatus.failed, error=str(exc)[:500],
            )

    # ---------- internes ----------

    def _loop_incremental(
        self,
        watched: WatchedTable,
        batch_size: int,
        max_rows: int,
        run: SyncRun,
        progress_cb: ProgressCb | None,
    ) -> int:
        import pandas as pd  # import lazy

        total = 0
        batches = 0
        cursor = watched.cursor_value
        remaining = max_rows

        while remaining > 0:
            limit = min(batch_size, remaining)
            rows, new_cursor = self._fetch_batch(watched, cursor, limit)
            if not rows:
                break

            df = pd.DataFrame(rows)
            self._loader.insert_from_dataframe(
                watched.ch_database, watched.ch_table, df,
            )
            # Mise a jour cursor + compteur apres CHAQUE lot (reprise OK)
            cursor = new_cursor
            if cursor is not None:
                self._store.set_watched_cursor(watched.id, cursor)
            total += len(df)
            remaining -= len(df)
            batches += 1
            if progress_cb:
                progress_cb(total, batches)
            if len(df) < limit:
                break   # dernier lot

        return total

    def _loop_full(
        self,
        watched: WatchedTable,
        batch_size: int,
        run: SyncRun,
        progress_cb: ProgressCb | None,
    ) -> int:
        """Lit PG ORDER BY key_column (ou PK implicite) par lots OFFSET/LIMIT.

        OFFSET/LIMIT est acceptable pour les tables <= 5M lignes (c'est la
        contrainte de FullRefreshStrategy).
        """
        import pandas as pd
        total = 0
        batches = 0
        offset = 0

        order = (
            sql.SQL("ORDER BY {col}").format(col=sql.Identifier(watched.key_column))
            if watched.key_column else sql.SQL("")
        )
        while True:
            q = sql.SQL(
                "SELECT * FROM {sch}.{tbl} {order} LIMIT %s OFFSET %s"
            ).format(
                sch=sql.Identifier(watched.pg_schema),
                tbl=sql.Identifier(watched.pg_table),
                order=order,
            )
            with self._pg.connect() as conn, conn.cursor() as cur:
                cur.execute(q, (batch_size, offset))
                rows = cur.fetchall()
            if not rows:
                break
            df = pd.DataFrame(rows)
            self._loader.insert_from_dataframe(
                watched.ch_database, watched.ch_table, df,
            )
            total += len(df)
            offset += len(df)
            batches += 1
            if progress_cb:
                progress_cb(total, batches)
            if len(df) < batch_size:
                break
        return total

    def _fetch_batch(
        self,
        watched: WatchedTable,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[dict], str | None]:
        """Lit un lot WHERE key_column > cursor ORDER BY key_column LIMIT.

        Retourne (rows, new_cursor). new_cursor = valeur du dernier key_column
        dans le lot, pour la prochaine iteration + persistance SQLite.
        """
        key_col = watched.key_column
        assert key_col is not None

        where = sql.SQL("")
        params: tuple = (limit,)
        if cursor is not None:
            where = sql.SQL("WHERE {col} > %s").format(col=sql.Identifier(key_col))
            params = (_coerce_cursor(cursor), limit)

        q = sql.SQL(
            "SELECT * FROM {sch}.{tbl} {where} ORDER BY {col} LIMIT %s"
        ).format(
            sch=sql.Identifier(watched.pg_schema),
            tbl=sql.Identifier(watched.pg_table),
            where=where,
            col=sql.Identifier(key_col),
        )
        with self._pg.connect() as conn, conn.cursor() as cur:
            cur.execute(q, params)
            rows = cur.fetchall()

        if not rows:
            return [], cursor
        last_key = rows[-1].get(key_col)
        new_cursor = str(last_key) if last_key is not None else cursor
        return rows, new_cursor


def _coerce_cursor(value: str):
    """Essaie int puis float, sinon garde la string (pour date ISO, UUID)."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    return value
