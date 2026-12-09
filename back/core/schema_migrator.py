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
import time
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

# Heartbeat du thread actif : periode entre deux ecritures en SQLite.
# Le cleanup au boot considere mort tout run sans heartbeat > HEARTBEAT_STALE_SEC.
HEARTBEAT_INTERVAL_SEC = 60
HEARTBEAT_STALE_SEC = 180

# Retry sur erreurs reseau transientes. Backoff exponentiel 1s, 2s, 4s.
NETWORK_RETRY_MAX = 3
NETWORK_RETRY_BACKOFF_BASE_SEC = 1.0


def _is_transient_network_error(exc: BaseException) -> bool:
    """Heuristique : True pour les erreurs reputees temporaires (retry conseille).

    On evite d'importer les modules pour ne pas lier la detection a leur
    version. Base sur le nom de la classe + le texte du message.
    """
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    transient_classes = (
        "connectionerror", "timeouterror", "operationalerror",
        "networkerror", "readtimeout", "writetimeout", "connecttimeout",
        "disconnectionerror", "connectionreseterror",
    )
    if any(tc in name for tc in transient_classes):
        return True
    transient_markers = (
        "connection refused", "connection reset", "timed out", "timeout",
        "temporarily unavailable", "broken pipe", "server closed the connection",
        "could not connect", "no route to host",
    )
    return any(m in msg for m in transient_markers)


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
        last_heartbeat = 0.0

        # Premier heartbeat au demarrage.
        self._store.heartbeat(run_id)

        try:
            for row in tables:
                # Annulation demandee ?
                if self._store.cancel_requested(run_id):
                    self._store.finish_run(run_id, SchemaRunStatus.cancelled)
                    self._store.refresh_counters(run_id)
                    return self._build_report(run_id, SchemaRunStatus.cancelled)

                # Heartbeat periodique (independant du temps passe sur une table).
                now = time.monotonic()
                if now - last_heartbeat >= HEARTBEAT_INTERVAL_SEC:
                    self._store.heartbeat(run_id)
                    last_heartbeat = now

                self._store.mark_table_running(row.id)
                if progress_cb:
                    progress_cb(row)

                self._migrate_one_table_with_retry(
                    run_id=run_id, row=row, plan=plan,
                )
                total_rows += 0  # compteur recalcule depuis SQLite via refresh_counters
                self._store.refresh_counters(run_id)

            # ---- Determination du statut final COHERENT ----
            final_tables = self._store.list_tables(run_id)
            n_ok = sum(1 for t in final_tables if t.status == TableMigrationStatus.ok)
            n_failed = sum(1 for t in final_tables
                           if t.status == TableMigrationStatus.failed)

            if n_failed == 0:
                status = SchemaRunStatus.completed
            elif n_ok > 0:
                # Au moins 1 OK et au moins 1 failed -> partiel
                status = SchemaRunStatus.completed_with_errors
            else:
                # 0 OK et >= 1 failed -> echec global
                status = SchemaRunStatus.failed

            self._store.finish_run(run_id, status)
            self._store.refresh_counters(run_id)
            return self._build_report(run_id, status)

        except Exception as exc:
            # Garde-fou : une exception echappee ne doit JAMAIS laisser le run
            # en 'running' indefiniment.
            logger.exception("schema_run_loop_crashed", run_id=run_id)
            self._store.finish_run(
                run_id, SchemaRunStatus.failed, error=str(exc)[:500],
            )
            return self._build_report(run_id, SchemaRunStatus.failed)

    def _migrate_one_table_with_retry(
        self, run_id: int, row: SchemaRunTable, plan: SchemaMigrationPlan,
    ) -> None:
        """Migre UNE table en retry contre les erreurs reseau transientes.

        Max NETWORK_RETRY_MAX tentatives, backoff exponentiel. En fin de boucle,
        la table est marquee ok/failed en SQLite — jamais laissee en 'running'.
        """
        attempt = 0
        last_error: str | None = None

        while attempt < NETWORK_RETRY_MAX:
            attempt += 1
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
                    return
                last_error = report.last_error or "migration status != completed"

                # Si l'erreur rapportee est transiente, on retry.
                if last_error and _is_transient_network_error(RuntimeError(last_error)):
                    if attempt < NETWORK_RETRY_MAX:
                        backoff = NETWORK_RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1))
                        logger.warning(
                            "schema_table_retry",
                            run_id=run_id, table=row.pg_table,
                            attempt=attempt, backoff=backoff,
                        )
                        time.sleep(backoff)
                        continue
                # Erreur definitive -> on marque failed, pas de retry.
                self._store.mark_table_done(
                    row.id, TableMigrationStatus.failed,
                    rows_copied=report.rows_copied,
                    migration_id=report.migration_id,
                    error=last_error,
                )
                return

            except Exception as exc:
                last_error = str(exc)[:500]
                if _is_transient_network_error(exc) and attempt < NETWORK_RETRY_MAX:
                    backoff = NETWORK_RETRY_BACKOFF_BASE_SEC * (2 ** (attempt - 1))
                    logger.warning(
                        "schema_table_retry_exc",
                        run_id=run_id, table=row.pg_table,
                        attempt=attempt, backoff=backoff, error=last_error,
                    )
                    time.sleep(backoff)
                    continue
                logger.exception(
                    "schema_table_failed",
                    schema_run_id=run_id, table=row.pg_table,
                )
                self._store.mark_table_done(
                    row.id, TableMigrationStatus.failed, error=last_error,
                )
                return

        # Tous les retries epuises
        self._store.mark_table_done(
            row.id, TableMigrationStatus.failed,
            error=f"Retries epuises ({NETWORK_RETRY_MAX}) : {last_error or 'inconnu'}",
        )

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
