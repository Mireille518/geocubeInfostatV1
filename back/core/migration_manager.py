"""Orchestration de la migration PostgreSQL -> ClickHouse (POC Phase 4).

Enchaine :
  1. describe_table (PG) pour connaitre colonnes, PK, geom/raster
  2. map_column(...) pour produire le plan de types CH
  3. ensure_database + create_table cote CH
  4. extractor.iter_batches_key_paged pour streamer PG par lots
  5. transformer.transform_rows pour chaque lot
  6. loader.insert_batch
  7. metadata/MigrationStateStore pour checkpoints et reprise

Garde-fous Phase 4 :
- max_rows OBLIGATOIRE au niveau API (empeche de migrer 1,2 To par accident)
- geometrie/raster detectees -> colonnes ignorees avec signalement UI
- lecture seule PG garantie par PostgresConnector
- dryrun ClickHouse pleinement supporte (logs seulement)
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from config.logging import get_logger
from core.clickhouse_connector import ClickHouseClient
from core.extractor import TableExtractor
from core.loader import ClickHouseLoader
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer, TableDetails
from core.transformer import (
    TransformationNotSupported,
    detect_unsupported_columns,
    transform_rows,
)
from core.type_mapper import ChTypeMapping, map_column
from metadata.migration_state import (
    MigrationRecord,
    MigrationStateStore,
    MigrationStatus,
)

logger = get_logger(__name__)


# Garde-fou : refus d'une migration de plus de N lignes sans demande explicite.
HARD_MAX_ROWS = 10_000_000


@dataclass
class MigrationPlan:
    pg_schema: str
    pg_table: str
    ch_database: str
    ch_table: str
    order_by: str
    batch_size: int
    max_rows: int                  # obligatoire, > 0
    truncate_before: bool = False  # TRUNCATE TABLE cote CH avant d'inserer
    ignored_columns: list[str] = None  # geom/raster detectes

    def __post_init__(self) -> None:
        if self.max_rows <= 0 or self.max_rows > HARD_MAX_ROWS:
            raise ValueError(
                f"max_rows doit etre entre 1 et {HARD_MAX_ROWS:_} "
                f"(Phase 4 POC : jamais la base entiere)."
            )
        if self.batch_size <= 0 or self.batch_size > 500_000:
            raise ValueError("batch_size doit etre entre 1 et 500_000")
        if self.ignored_columns is None:
            self.ignored_columns = []


@dataclass
class MigrationReport:
    migration_id: int
    rows_copied: int
    batches: int
    duration_s: float
    status: str
    last_error: str | None
    ignored_columns: list[str]


ProgressCb = Callable[[MigrationRecord, int, int], None]
"""Callback: (record, rows_in_batch, rows_copied_total)."""


class MigrationManager:
    """Point d'entree unique pour piloter une migration."""

    def __init__(
        self,
        pg_connector: PostgresConnector,
        ch_client: ClickHouseClient,
        state: MigrationStateStore,
    ) -> None:
        self._pg = pg_connector
        self._ch = ch_client
        self._state = state
        self._analyzer = SchemaAnalyzer(pg_connector)
        self._extractor = TableExtractor(pg_connector)
        self._loader = ClickHouseLoader(ch_client)

    def prepare(self, plan: MigrationPlan) -> tuple[TableDetails, list[ChTypeMapping]]:
        """Decrit la table source et construit le plan de types CH.

        Retire geometries / rasters si presents (POC Phase 4).
        """
        details = self._analyzer.describe_table(plan.pg_schema, plan.pg_table)

        # Signal geom/raster : on NE les migre pas en Phase 4.
        geom_names = {g.column for g in details.geometry_columns}
        raster_names = {r.column for r in details.raster_columns}
        ignored = sorted(geom_names | raster_names)
        plan.ignored_columns = ignored

        kept = [c for c in details.columns if c.column.name not in geom_names | raster_names]
        if not kept:
            raise TransformationNotSupported(
                "Toutes les colonnes de cette table sont geometriques ou raster : "
                "Phase 4 ne peut pas la migrer. Choisissez une table relationnelle."
            )

        mappings = [map_column(c.column) for c in kept]
        return details, mappings

    def run(
        self,
        plan: MigrationPlan,
        progress_cb: ProgressCb | None = None,
    ) -> MigrationReport:
        """Lance la migration complete ; reprise automatique si etat existant."""
        details, mappings = self.prepare(plan)

        # Enregistrement SQLite (idempotent).
        total_rows_est = details.info.estimated_rows or None
        record = self._state.get_or_create(
            pg_schema=plan.pg_schema,
            pg_table=plan.pg_table,
            ch_database=plan.ch_database,
            ch_table=plan.ch_table,
            batch_size=plan.batch_size,
            order_by=plan.order_by,
            total_rows=total_rows_est,
        )

        # Creation de la base et de la table CH (idempotente).
        self._loader.ensure_database(plan.ch_database)
        ch_cols = [(m.column, m.ch_type) for m in mappings]
        self._loader.create_table(
            database=plan.ch_database,
            table=plan.ch_table,
            ch_columns=ch_cols,
            order_by=plan.order_by,
        )

        if plan.truncate_before:
            self._loader.truncate_table(plan.ch_database, plan.ch_table)
            self._state.reset(record.id)
            record = self._state.get(record.id)  # re-lire apres reset

        self._state.mark_started(record.id)

        kept_cols = [m.column for m in mappings]
        start_after = record.checkpoint_key
        rows_copied = record.rows_copied
        batch_count = 0
        start_time = time.monotonic()
        last_error: str | None = None

        try:
            remaining = plan.max_rows - rows_copied
            if remaining <= 0:
                self._state.mark_finished(record.id, success=True)
                return MigrationReport(
                    migration_id=record.id,
                    rows_copied=rows_copied,
                    batches=0,
                    duration_s=0.0,
                    status=MigrationStatus.completed.value,
                    last_error=None,
                    ignored_columns=plan.ignored_columns,
                )

            for batch in self._extractor.iter_batches_key_paged(
                schema=plan.pg_schema,
                table=plan.pg_table,
                order_by=plan.order_by,
                batch_size=plan.batch_size,
                start_after=start_after,
                max_rows=remaining,
            ):
                batch_started = datetime.now(timezone.utc).isoformat(timespec="seconds")
                t0 = time.monotonic()

                transformed = transform_rows(
                    rows=batch.rows,
                    columns=batch.columns,
                    skip_columns=plan.ignored_columns,
                )

                if transformed.columns != kept_cols:
                    missing = set(kept_cols) - set(transformed.columns)
                    extra = set(transformed.columns) - set(kept_cols)
                    raise RuntimeError(
                        f"Divergence de colonnes entre plan et extraction "
                        f"(manquant={missing}, inattendu={extra})"
                    )

                load_res = self._loader.insert_batch(
                    database=plan.ch_database,
                    table=plan.ch_table,
                    columns=transformed.columns,
                    rows=transformed.rows,
                )

                rows_copied += load_res.rows_inserted
                batch_count += 1
                duration_ms = int((time.monotonic() - t0) * 1000)

                self._state.record_batch(
                    migration_id=record.id,
                    batch_index=batch.index,
                    rows_in_batch=load_res.rows_inserted,
                    new_offset=record.last_offset + load_res.rows_inserted,
                    rows_copied_total=rows_copied,
                    checkpoint_key=batch.checkpoint_key,
                    started_at=batch_started,
                    duration_ms=duration_ms,
                    ok=True,
                )

                refreshed = self._state.get(record.id)
                if refreshed is not None and progress_cb:
                    progress_cb(refreshed, load_res.rows_inserted, rows_copied)

            self._state.mark_finished(record.id, success=True)
            return MigrationReport(
                migration_id=record.id,
                rows_copied=rows_copied,
                batches=batch_count,
                duration_s=time.monotonic() - start_time,
                status=MigrationStatus.completed.value,
                last_error=None,
                ignored_columns=plan.ignored_columns,
            )

        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            logger.exception("migration_failed", migration_id=record.id)
            self._state.mark_finished(record.id, success=False, error=last_error)
            return MigrationReport(
                migration_id=record.id,
                rows_copied=rows_copied,
                batches=batch_count,
                duration_s=time.monotonic() - start_time,
                status=MigrationStatus.failed.value,
                last_error=last_error,
                ignored_columns=plan.ignored_columns,
            )
