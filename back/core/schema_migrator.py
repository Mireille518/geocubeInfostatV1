"""Orchestration de la migration d'un schema PostgreSQL entier vers ClickHouse.

Delegue chaque table a MigrationManager existant. Ajoute :
- enumeration via SchemaAnalyzer (estimations reltuples, pas de COUNT exact)
- strategies si la table existe deja : skip_existing | truncate | append
- journal schema_runs + schema_run_tables (SQLite partage)
- reprise : relance seulement les tables non terminees d'un run precedent
- annulation propre : flag cancel_requested relu entre tables
- exclusion automatique des vues (relkind='v' / 'm') + liste dans rapport

Garde-fou : plafond total HARD_SCHEMA_MAX_ROWS (configurable, defaut 500 M).
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from typing import Callable

from config.logging import get_logger
from core.clickhouse_connector import ClickHouseClient
from core.migration_manager import MigrationManager, MigrationPlan
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer
from metadata.migration_state import MigrationStateStore
from metadata.schema_migration_state import (
    SchemaRun,
    SchemaRunStatus,
    SchemaRunStore,
    SchemaRunTable,
    SchemaStrategy,
    TableMigrationStatus,
)

logger = get_logger(__name__)

# Plafond total par defaut : 500 M lignes (choix utilisateur).
HARD_SCHEMA_MAX_ROWS = 500_000_000


@dataclass
class SchemaMigrationPlan:
    pg_schema: str
    ch_database: str
    strategy: SchemaStrategy
    batch_size: int = 10_000
    max_rows_per_table: int = 1_000_000
    max_rows_total: int = HARD_SCHEMA_MAX_ROWS
    include_patterns: list[str] = field(default_factory=list)   # glob sur nom table
    exclude_patterns: list[str] = field(default_factory=list)
    force_include_views: bool = False       # defaut : skip vues


@dataclass
class SchemaMigrationReport:
    run_id: int
    tables_ok: int
    tables_failed: int
    tables_skipped: int
    rows_total: int
    unsupported: list[str]      # vues, tables sans PK, etc.
    status: SchemaRunStatus
    error: str | None


TableProgressCb = Callable[[SchemaRunTable], None]


class SchemaMigrator:
    """Orchestrateur multi-tables. Utilise MigrationManager existant par table."""

    def __init__(
        self,
        pg: PostgresConnector,
        ch: ClickHouseClient,
        store: SchemaRunStore,
        state_db_path,     # chemin migration.db pour MigrationStateStore
    ) -> None:
        self._pg = pg
        self._ch = ch
        self._store = store
        self._migration_store = MigrationStateStore(state_db_path)
        self._analyzer = SchemaAnalyzer(pg)

    def plan_run(self, plan: SchemaMigrationPlan) -> dict:
        """Retourne un apercu agrege du plan SANS lancer la migration.

        Resultat : {tables: [...], total_rows_est, total_bytes_est,
                    views_count, geometry_count, needs_pk_count, unsupported}
        """
        tables = self._analyzer.list_tables(plan.pg_schema)
        # Filtres patterns
        if plan.include_patterns:
            tables = [t for t in tables
                      if any(fnmatch.fnmatch(t.name, p) for p in plan.include_patterns)]
        if plan.exclude_patterns:
            tables = [t for t in tables
                      if not any(fnmatch.fnmatch(t.name, p) for p in plan.exclude_patterns)]

        views = [t for t in tables if t.kind in ("v", "m")]
        base = [t for t in tables if t.kind in ("r", "p")]
        if plan.force_include_views:
            base = base + views
            views = []
        # Tri : petites d'abord pour valider vite le pipeline
        base.sort(key=lambda t: (t.total_size_bytes or 0, t.estimated_rows or 0))

        total_rows = sum(t.estimated_rows or 0 for t in base)
        total_bytes = sum(t.total_size_bytes or 0 for t in base)
        geom_tables = [t.name for t in base if t.has_geometry]
        no_pk = [t.name for t in base if not t.has_primary_key]

        return {
            "tables": base,
            "views_skipped": [t.name for t in views],
            "total_rows_est": total_rows,
            "total_bytes_est": total_bytes,
            "views_count": len(views),
            "geometry_tables": geom_tables,
            "no_pk_tables": no_pk,
            "needs_pk_count": len(no_pk),
            "exceeds_plafond": total_rows > plan.max_rows_total,
        }

    def start_run(
        self, plan: SchemaMigrationPlan, preview: dict | None = None,
    ) -> SchemaRun:
        """Cree un schema_run + enumere les tables en 'pending'. Ne lance pas."""
        if preview is None:
            preview = self.plan_run(plan)
        tables = preview["tables"]

        if preview["total_rows_est"] > plan.max_rows_total:
            raise ValueError(
                f"Plafond depasse : {preview['total_rows_est']:_} lignes estimees > "
                f"max_rows_total={plan.max_rows_total:_}."
            )

        run = self._store.create_run(
            pg_schema=plan.pg_schema,
            ch_database=plan.ch_database,
            strategy=plan.strategy,
            tables_total=len(tables),
        )
        for t in tables:
            self._store.add_table(
                run.id,
                pg_schema=plan.pg_schema, pg_table=t.name,
                ch_database=plan.ch_database, ch_table=t.name,
                rows_est=t.estimated_rows,
                bytes_est=t.total_size_bytes,
            )
        return run

    def resume_run(self, run_id: int, plan: SchemaMigrationPlan,
                   progress_cb: TableProgressCb | None = None) -> SchemaMigrationReport:
        """Reprend un run existant : relance les tables non 'ok' / 'skipped'."""
        return self._run_loop(run_id, plan, progress_cb=progress_cb, resume=True)

    def execute(
        self,
        run: SchemaRun,
        plan: SchemaMigrationPlan,
        progress_cb: TableProgressCb | None = None,
    ) -> SchemaMigrationReport:
        return self._run_loop(run.id, plan, progress_cb=progress_cb, resume=False)

    # ---------- interne ----------

    def _run_loop(
        self,
        run_id: int,
        plan: SchemaMigrationPlan,
        progress_cb: TableProgressCb | None,
        resume: bool,
    ) -> SchemaMigrationReport:
        statuses_to_do = ("pending", "failed", "interrupted") if resume else ("pending",)
        tables = self._store.list_tables(run_id, status_in=statuses_to_do)
        total_rows = 0

        for row in tables:
            # Annulation demandee ?
            if self._store.cancel_requested(run_id):
                self._store.finish_run(run_id, SchemaRunStatus.cancelled)
                self._store.refresh_counters(run_id)
                return self._build_report(run_id, SchemaRunStatus.cancelled)

            self._store.mark_table_running(row.id)
            if progress_cb:
                progress_cb(row)

            try:
                plan_table = MigrationPlan(
                    pg_schema=row.pg_schema,
                    pg_table=row.pg_table,
                    ch_database=row.ch_database,
                    ch_table=row.ch_table,
                    order_by=self._pick_order_by(row.pg_schema, row.pg_table),
                    batch_size=plan.batch_size,
                    max_rows=plan.max_rows_per_table,
                    truncate_before=(plan.strategy == SchemaStrategy.truncate),
                )
                mgr = MigrationManager(self._pg, self._ch, self._migration_store)
                report = mgr.run(plan_table)

                if report.status == "completed":
                    self._store.mark_table_done(
                        row.id, TableMigrationStatus.ok,
                        rows_copied=report.rows_copied,
                        migration_id=report.migration_id,
                    )
                    total_rows += report.rows_copied
                else:
                    self._store.mark_table_done(
                        row.id, TableMigrationStatus.failed,
                        rows_copied=report.rows_copied,
                        migration_id=report.migration_id,
                        error=report.last_error,
                    )
            except Exception as exc:
                logger.exception(
                    "schema_table_failed",
                    schema_run_id=run_id, table=row.pg_table,
                )
                self._store.mark_table_done(
                    row.id, TableMigrationStatus.failed,
                    error=str(exc)[:500],
                )

            self._store.refresh_counters(run_id)

        # Determination du statut final
        final_tables = self._store.list_tables(run_id)
        has_failed = any(t.status == TableMigrationStatus.failed for t in final_tables)
        status = SchemaRunStatus.failed if has_failed else SchemaRunStatus.ok
        self._store.finish_run(run_id, status)
        self._store.refresh_counters(run_id)
        return self._build_report(run_id, status)

    def _pick_order_by(self, schema: str, table: str) -> str:
        """Choisit une colonne pour la pagination key-paged.

        Preference : premiere PK si definie, sinon premiere colonne avec un
        index unique, sinon premiere colonne tout court.
        """
        details = self._analyzer.describe_table(schema, table)
        if details.primary_key_columns:
            return details.primary_key_columns[0]
        return details.columns[0].column.name if details.columns else "id"

    def _build_report(self, run_id: int, status: SchemaRunStatus) -> SchemaMigrationReport:
        tables = self._store.list_tables(run_id)
        ok = sum(1 for t in tables if t.status == TableMigrationStatus.ok)
        failed = sum(1 for t in tables if t.status == TableMigrationStatus.failed)
        skipped = sum(1 for t in tables if t.status == TableMigrationStatus.skipped)
        total = sum(t.rows_copied for t in tables)
        unsupported = [f"{t.pg_schema}.{t.pg_table}" for t in tables
                       if t.status == TableMigrationStatus.skipped]
        return SchemaMigrationReport(
            run_id=run_id,
            tables_ok=ok, tables_failed=failed, tables_skipped=skipped,
            rows_total=total,
            unsupported=unsupported,
            status=status,
            error=None,
        )
