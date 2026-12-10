"""Page Dashboard : vue d'ensemble de l'activite de migration.

Les indicateurs sont calcules a partir de sources REELLES :
- SQLite migration.db pour l'historique
- Connecteurs PG/CH pour les statuts de connexion
- SchemaAnalyzer pour le decompte de schemas/tables (si PG connecte)

Aucune valeur fictive. Si une source n'est pas accessible, on affiche un
tiret et un badge explicatif, pas de donnee inventee.
"""
from __future__ import annotations

from datetime import datetime, timezone

import humanize
import pandas as pd
import streamlit as st

from config.logging import get_logger
from config.settings import PostgresSettings, is_demo_mode, settings
from core.clickhouse_connector import make_client
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer
from metadata.migration_state import MigrationStateStore, MigrationStatus
from ui._assets import page_header, status_badge

logger = get_logger(__name__)


def _effective_pg_settings() -> PostgresSettings:
    """Retourne la config PG active : override session (page Connexions) ou .env."""
    override = st.session_state.get("_pg_override")
    return override if isinstance(override, PostgresSettings) else settings.postgres


@st.cache_data(ttl=60, show_spinner=False)
def _pg_overview(pg_signature: str) -> dict:
    """Interroge la source PG et renvoie des compteurs (schemas, tables, taille).

    En cas d'erreur, renvoie un dict `{"ok": False, "error": str}` sans
    lever : le dashboard affichera des tirets, pas un ecran rouge.
    """
    _ = pg_signature
    cfg = _effective_pg_settings()
    if is_demo_mode() or not cfg.is_configured():
        return {"ok": False, "error": "PG non configure (mode demo ou .env vide)."}
    try:
        connector = PostgresConnector(cfg)
        analyzer = SchemaAnalyzer(connector)
        schemas = analyzer.list_schemas()
        # Taille totale et compte de tables : une seule requete agregee (perf)
        with connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*)                                        AS n_tables,
                    COALESCE(SUM(pg_total_relation_size(c.oid)),0)  AS total_bytes,
                    COALESCE(SUM(c.reltuples)::bigint, 0)           AS total_rows_est
                FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r','p','m')
                  AND n.nspname NOT LIKE 'pg\\_%%' ESCAPE '\\'
                  AND n.nspname <> 'information_schema'
                """
            )
            row = cur.fetchone() or {}
        return {
            "ok": True,
            "schemas_count": len(schemas),
            "schemas": schemas,
            "tables_count": int(row.get("n_tables", 0)),
            "total_bytes": int(row.get("total_bytes", 0)),
            "total_rows_est": int(row.get("total_rows_est", 0)),
        }
    except Exception as exc:
        logger.warning("dashboard_pg_overview_failed", error=str(exc))
        return {"ok": False, "error": str(exc)[:200]}


@st.cache_data(ttl=60, show_spinner=False)
def _ch_overview(ch_signature: str) -> dict:
    """Interroge CH : version + bases visibles. Erreur -> dict sans raise."""
    _ = ch_signature
    try:
        client = make_client(settings.clickhouse)
        status = client.test_connection()
        return {
            "ok": status.ok,
            "mode": status.mode,
            "version": status.server_version,
            "current_database": status.current_database,
            "databases": status.databases,
            "message": status.message,
        }
    except Exception as exc:
        logger.warning("dashboard_ch_overview_failed", error=str(exc))
        return {"ok": False, "error": str(exc)[:200]}


def _history_overview() -> dict:
    """Decompte depuis SQLite migration.db. Zero bruit si rien."""
    store = MigrationStateStore(settings.migration.state_db_path)
    records = store.list_all()
    completed = [r for r in records if r.status == MigrationStatus.completed]
    running = [r for r in records if r.status == MigrationStatus.running]
    failed = [r for r in records if r.status == MigrationStatus.failed]
    rows_total = sum(r.rows_copied for r in records)
    last_record = records[0] if records else None
    return {
        "total_migrations": len(records),
        "completed": len(completed),
        "running": len(running),
        "failed": len(failed),
        "rows_migrated": rows_total,
        "last_record": last_record,
        "records": records,
    }


def render() -> None:
    page_header("tableaudebord.png", "Tableau de bord GeoCube", alt="Icone tableau de bord")
    st.caption(
        "Vue d'ensemble de l'activite de migration. Les chiffres proviennent "
        "des bases connectees et du journal local (metadata/migration.db)."
    )

    cfg = _effective_pg_settings()
    pg_sig = f"{cfg.host}:{cfg.port}/{cfg.database}?u={cfg.user}"
    ch_sig = f"{settings.clickhouse.host}:{settings.clickhouse.port}/{settings.clickhouse.database}"

    with st.spinner("Collecte des indicateurs..."):
        pg = _pg_overview(pg_sig)
        ch = _ch_overview(ch_sig)
        hist = _history_overview()

    # --- Bandeau de statut connexions ---
    c1, c2 = st.columns(2)
    _status_card(c1, "PostgreSQL", pg.get("ok"), pg.get("error"), icon=":material/database:")
    _status_card(c2, "ClickHouse", ch.get("ok"), ch.get("error") or ch.get("message", ""), icon=":material/dns:")

    st.divider()

    # --- Metriques principales ---
    st.subheader("Volumes source (PostgreSQL)")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Schemas", pg["schemas_count"] if pg.get("ok") else "—")
    m2.metric("Tables", pg["tables_count"] if pg.get("ok") else "—")
    m3.metric(
        "Taille totale",
        humanize.naturalsize(pg["total_bytes"], binary=True) if pg.get("ok") else "—",
    )
    m4.metric(
        "Lignes (est.)",
        f"{pg['total_rows_est']:_}".replace("_", " ") if pg.get("ok") else "—",
    )

    st.subheader("Migrations (journal local)")
    n1, n2, n3, n4 = st.columns(4)
    n1.metric("Total", hist["total_migrations"])
    n2.metric("Reussies", hist["completed"])
    n3.metric("En cours", hist["running"])
    n4.metric(
        "Echecs",
        hist["failed"],
        delta=None if hist["failed"] == 0 else f"-{hist['failed']}",
        delta_color="inverse",
    )

    # --- Derniere activite ---
    last = hist.get("last_record")
    if last:
        st.markdown(
            f"**Derniere operation** : `{last.pg_schema}.{last.pg_table}` "
            f"→ `{last.ch_database}.{last.ch_table}` "
            f"— statut : `{last.status.value}` "
            f"— {last.rows_copied:,} lignes "
            f"— demarree le {last.started_at or '?'}"
            .replace(",", " ")
        )

    # --- Historique recent ---
    st.divider()
    st.subheader("Historique recent")
    if not hist["records"]:
        st.info(
            "Aucune migration enregistree pour le moment. "
            "Rendez-vous sur la page **Migration** pour en lancer une "
            "(controlee, bornee a 10 000 lignes par defaut)."
        )
    else:
        df = pd.DataFrame(
            [
                {
                    "Source": f"{r.pg_schema}.{r.pg_table}",
                    "Cible": f"{r.ch_database}.{r.ch_table}",
                    "Statut": r.status.value,
                    "Lignes": r.rows_copied,
                    "Demarree": r.started_at or "",
                    "Terminee": r.finished_at or "",
                }
                for r in hist["records"][:10]
            ]
        )
        st.dataframe(df, hide_index=True, width="stretch")
        # Graphe simple : lignes migrees par statut (pas de chart pour peu)
        if hist["completed"] + hist["running"] + hist["failed"] > 0:
            chart_df = pd.DataFrame(
                {
                    "Statut": ["Reussies", "En cours", "Echecs"],
                    "Migrations": [hist["completed"], hist["running"], hist["failed"]],
                }
            ).set_index("Statut")
            st.bar_chart(chart_df, horizontal=True)

    # --- Diagnostic environnement ---
    with st.expander(":material/settings: Environnement charge"):
        st.write(
            {
                "APP_ENV": settings.app_env.value,
                "LOG_LEVEL": settings.log_level,
                "LOG_DIR": str(settings.log_dir),
                "STATE_DB": str(settings.migration.state_db_path),
                "BATCH_SIZE_DEFAULT": settings.migration.batch_size_default,
                "HARD_MAX_ROWS": 10_000_000,
                "CH_MODE": settings.clickhouse.mode.value,
                "CH_VERSION": ch.get("version") if ch.get("ok") else "—",
                "DEMO_MODE": is_demo_mode(),
                "MAJ_DASHBOARD": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )


def _status_card(col, label: str, ok: bool | None, detail: str, icon: str) -> None:
    """Carte 'KO/OK' coloree pour une connexion : badge pill + ligne discrete."""
    with col:
        with st.container(border=True):
            with st.container(horizontal=True, vertical_alignment="center"):
                st.markdown(f"**{label}**")
                if ok:
                    status_badge("completed", text="Connecte")
                elif ok is False:
                    status_badge("failed", text="Indisponible")
                else:
                    status_badge("pending", text="Non teste")
            if ok is False and detail:
                st.caption(detail)
