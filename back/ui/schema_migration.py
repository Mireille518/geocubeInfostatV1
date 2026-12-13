"""Page Streamlit « Migration d'un schema entier ».

3 onglets :
- Nouveau plan      : selection schema + strategie + patterns, apercu agrege
- Executions        : runs en cours ou termines, tableau par table avec statut
- Historique        : rapport telechargeable

Contraintes :
- Pas de COUNT(*) sur grosses tables (uniquement reltuples via SchemaAnalyzer)
- Pour les grosses tables, le MigrationManager existant utilise deja un
  curseur key-paged : pas d'OFFSET
- Vues PG : skip + listees dans le resume (choix valide)
- Plafond total : 500 M lignes (choix valide), confirmation si depasse
"""
from __future__ import annotations

import threading
import time
from dataclasses import asdict

import humanize
import pandas as pd
import streamlit as st

from config.logging import get_logger
from config.settings import PostgresSettings, is_demo_mode, settings
from core.clickhouse_connector import make_client
from core.loader import sanitize_ch_identifier
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer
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
from ui._assets import page_header, status_badge

logger = get_logger(__name__)


def _effective_pg_settings() -> PostgresSettings:
    override = st.session_state.get("_pg_override")
    return override if isinstance(override, PostgresSettings) else settings.postgres


def _store() -> SchemaRunStore:
    return SchemaRunStore(settings.migration.state_db_path)


def render() -> None:
    page_header("migration.png", "Migration d'un schema entier",
                alt="Icone migration schema")
    st.caption(
        "Migre toutes les tables d'un schema PostgreSQL vers ClickHouse. "
        "Les vues sont ignorees et listees dans le rapport. "
        "Plafond par defaut : 500 M lignes au total."
    )

    # Cleanup au boot : reconcilie les runs 'running' sans heartbeat recent.
    stale_ids = _store().mark_stale_runs_paused(threshold_seconds=180)
    if stale_ids:
        st.warning(
            f"{len(stale_ids)} run(s) interrompu(s) detecte(s) et marque(s) "
            f"'paused' (heartbeat stale > 3 min). Reprise possible via l'onglet "
            "**Executions**.",
            icon=":material/warning:",
        )

    cfg = _effective_pg_settings()
    if not cfg.is_configured():
        st.warning(
            "Aucune connexion PostgreSQL configuree. "
            "Allez sur **Connexions** pour renseigner l'acces a GeoCube.",
            icon=":material/link_off:",
        )
        return

    tabs = st.tabs(["Nouveau plan", "Executions", "Historique"])
    with tabs[0]:
        _tab_new_plan()
    with tabs[1]:
        _tab_executions()
    with tabs[2]:
        _tab_history()


# ---------- onglet 1 : nouveau plan ----------

def _tab_new_plan() -> None:
    cfg = _effective_pg_settings()
    pg = PostgresConnector(cfg)
    analyzer = SchemaAnalyzer(pg)

    try:
        schemas = analyzer.list_schemas()
    except Exception as exc:
        st.error(f"Impossible de lister les schemas : {exc}")
        return
    if not schemas:
        st.info("Aucun schema utilisateur accessible.")
        return

    pg_schema = st.selectbox("Schema source", schemas, key="sm_schema")
    # Un schema PG = une base CH (preserve l'organisation PG cote cible).
    # Cle de session dependante du schema : si l'utilisateur edite la base
    # pour `paca`, l'edition ne contamine pas la valeur par defaut proposee
    # pour `autre_schema` au changement de selection.
    default_ch_db = sanitize_ch_identifier(pg_schema, fallback="geocube")
    ch_database = st.text_input(
        "Base cible CH",
        value=default_ch_db,
        key=f"sm_ch_db::{pg_schema}",
        help=(
            "Par defaut, une base ClickHouse portant le nom du schema source est "
            "proposee et sera creee si elle n'existe pas (ensure_database). "
            "Modifiable pour regrouper plusieurs schemas dans une meme base."
        ),
    )

    c1, c2 = st.columns(2)
    strategy_label = c1.selectbox(
        "Si la table CH existe deja",
        options=[
            "skip_existing (ignorer et passer a la suivante)",
            "truncate (vider puis remplir)",
            "append (ajouter aux donnees existantes)",
        ],
    )
    strategy = {
        "skip_existing (ignorer et passer a la suivante)": SchemaStrategy.skip_existing,
        "truncate (vider puis remplir)": SchemaStrategy.truncate,
        "append (ajouter aux donnees existantes)": SchemaStrategy.append,
    }[strategy_label]

    batch_size = c2.number_input(
        "Taille des lots", min_value=100, max_value=500_000,
        value=10_000, step=500,
    )

    c3, c4 = st.columns(2)
    max_rows_per_table = c3.number_input(
        "Plafond par table", min_value=1_000, max_value=10_000_000,
        value=1_000_000, step=10_000,
    )
    max_rows_total = c4.number_input(
        "Plafond total", min_value=1_000, max_value=HARD_SCHEMA_MAX_ROWS,
        value=HARD_SCHEMA_MAX_ROWS, step=1_000_000,
    )

    include = st.text_input(
        "Patterns a inclure (glob, separes par ,)",
        placeholder="t_dim_*, t_fact_*",
        help="Vide = toutes les tables.",
    )
    exclude = st.text_input(
        "Patterns a exclure", placeholder="t_tmp_*, t_old_*",
    )

    plan = SchemaMigrationPlan(
        pg_schema=pg_schema,
        ch_database=ch_database.strip(),
        strategy=strategy,
        batch_size=int(batch_size),
        max_rows_per_table=int(max_rows_per_table),
        max_rows_total=int(max_rows_total),
        include_patterns=[s.strip() for s in include.split(",") if s.strip()],
        exclude_patterns=[s.strip() for s in exclude.split(",") if s.strip()],
    )

    # --- apercu ---
    ch_mock = make_client(settings.clickhouse)
    mig = SchemaMigrator(pg, ch_mock, _store(), settings.migration.state_db_path)

    if st.button(":material/search: Analyser le schema"):
        try:
            with st.spinner("Lecture des metadonnees PG..."):
                preview = mig.plan_run(plan)
            st.session_state["_schema_preview"] = preview
            st.session_state["_schema_plan"] = asdict(plan)
            st.session_state["_schema_plan_obj"] = plan   # garde l'objet
        except Exception as exc:
            st.error(f"Analyse echouee : {exc}")
            return

    preview = st.session_state.get("_schema_preview")
    if not preview:
        return

    _render_plan_preview(preview, plan)

    demo = is_demo_mode()
    if st.button(
        ":material/rocket_launch: Lancer la migration du schema",
        type="primary",
        disabled=demo or preview["exceeds_plafond"],
        help=("Mode demo actif." if demo else
              "Plafond depasse, reduisez le perimetre."
              if preview["exceeds_plafond"] else None),
    ):
        _launch_run(mig, plan, preview)


def _render_plan_preview(preview: dict, plan: SchemaMigrationPlan) -> None:
    st.subheader("Apercu agrege")
    c = st.columns(5)
    c[0].metric("Tables", len(preview["tables"]))
    c[1].metric(
        "Lignes (est.)",
        f"{preview['total_rows_est']:_}".replace("_", " "),
    )
    c[2].metric(
        "Taille",
        humanize.naturalsize(preview["total_bytes_est"], binary=True),
    )
    c[3].metric("Vues ignorees", preview["views_count"])
    c[4].metric("Sans PK", preview["needs_pk_count"])

    if preview["exceeds_plafond"]:
        st.error(
            f"Plafond depasse : {preview['total_rows_est']:_} > "
            f"{plan.max_rows_total:_}. Reduisez via filtres ou augmentez le plafond."
            .replace("_", " "),
            icon=":material/warning:",
        )

    if preview["views_skipped"]:
        with st.expander(f"Vues ignorees ({len(preview['views_skipped'])})"):
            st.write(", ".join(preview["views_skipped"]))
    if preview["geometry_tables"]:
        with st.expander(f"Tables avec geometrie ({len(preview['geometry_tables'])}) - "
                         "colonnes geom seront ignorees"):
            st.write(", ".join(preview["geometry_tables"]))
    if preview["no_pk_tables"]:
        with st.expander(f"Tables sans cle primaire ({len(preview['no_pk_tables'])}) - "
                         "pagination par 1ere colonne"):
            st.write(", ".join(preview["no_pk_tables"]))

    with st.expander("Liste des tables", expanded=False):
        df = pd.DataFrame([
            {
                "Nom": t.name,
                "Lignes (est.)": t.estimated_rows,
                "Taille": humanize.naturalsize(t.total_size_bytes or 0, binary=True),
                "PK": "oui" if t.has_primary_key else "non",
                "Geom": "oui" if t.has_geometry else "",
            }
            for t in preview["tables"]
        ])
        st.dataframe(df, hide_index=True, width="stretch")


def _launch_run(mig: SchemaMigrator, plan: SchemaMigrationPlan, preview: dict) -> None:
    # Pre-flight : refuser de creer un run si la config PG n'est pas
    # exploitable depuis le thread de fond. Evite les historiques pollues
    # par N erreurs identiques "Configuration PG incomplete".
    pg_cfg_check = _effective_pg_settings()
    if not pg_cfg_check.is_configured():
        st.error(
            "Configuration PostgreSQL incomplete (hote, utilisateur ou base "
            "manquants). Renseignez d'abord la page **Connexions** OU "
            "mettez a jour `.env` (sans BOM), puis relancez.",
            icon=":material/error:",
        )
        return

    try:
        run = mig.start_run(plan, preview=preview)
    except ValueError as exc:
        st.error(str(exc))
        return

    st.session_state["_current_schema_run"] = run.id

    # CRITIQUE : on capture ici (dans le main thread) les settings PG/CH
    # effectifs AVANT de lancer le thread. `st.session_state` est inaccessible
    # depuis un thread daemon (ScriptRunContext), donc `_effective_pg_settings()`
    # appele depuis le thread retombait sur `.env` et perdait l'override UI
    # page Connexions. Resultat : toutes les tables echouaient avec
    # "Configuration PostgreSQL incomplete" alors que l'UI etait OK.
    pg_cfg = _effective_pg_settings()
    ch_cfg = settings.clickhouse
    state_db = settings.migration.state_db_path

    # Lancement reel en thread de fond (daemon=True pour ne pas bloquer le
    # process principal si l'utilisateur ferme Streamlit).
    def _bg_execute(
        run_id: int, plan: SchemaMigrationPlan,
        pg_cfg: PostgresSettings, ch_cfg, state_db_path,
    ) -> None:
        try:
            # On reconstruit le migrator cote thread avec les settings capturees
            # cote main thread. Les connecteurs psycopg3 ne sont pas thread-safe
            # au niveau connexion, donc chaque thread a les siens.
            local_pg = PostgresConnector(pg_cfg)
            local_ch = make_client(ch_cfg)
            local_store = SchemaRunStore(state_db_path)
            local_mig = SchemaMigrator(
                local_pg, local_ch, local_store, state_db_path,
            )
            run_obj = local_store.get_run(run_id)
            if run_obj is None:
                logger.error("bg_execute_run_not_found", run_id=run_id)
                return
            local_mig.execute(run_obj, plan)
        except Exception:
            # Garde-fou : SchemaMigrator._run_loop a deja son propre garde-fou
            # qui ecrit 'failed' en SQLite. Ici on log seulement.
            logger.exception("bg_execute_crashed", run_id=run_id)

    t = threading.Thread(
        target=_bg_execute,
        args=(run.id, plan, pg_cfg, ch_cfg, state_db),
        daemon=True,
        name=f"schema_run_{run.id}",
    )
    t.start()

    st.success(
        f"Run #{run.id} lance en arriere-plan avec {len(preview['tables'])} "
        "tables. Allez dans l'onglet **Executions** pour suivre la progression "
        "en temps reel.",
        icon=":material/rocket_launch:",
    )


# ---------- onglet 2 : executions ----------

def _tab_executions() -> None:
    store = _store()
    runs = store.list_runs(limit=20)
    if not runs:
        st.info("Aucune execution. Creez un plan dans l'onglet precedent.")
        return

    labels = {r.id: f"#{r.id} {r.pg_schema} -> {r.ch_database}"
              for r in runs}
    sel = st.selectbox("Run", list(labels.keys()), format_func=lambda x: labels[x])
    if sel is None:
        return
    _render_run_details(sel)


@st.fragment(run_every="2s")
def _render_run_details(run_id: int) -> None:
    """Fragment auto-refresh toutes les 2s pendant l'execution.

    Relit SQLite a chaque tick. Si le run est termine, s'arrete d'elle-meme
    (en fait Streamlit continue le rerun mais le contenu ne change plus).
    """
    store = _store()
    run = store.get_run(run_id)
    if run is None:
        st.error(f"Run #{run_id} introuvable.")
        return

    # Statut en badge pill (visible, colore) au-dessus des compteurs.
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption("Statut :")
        status_badge(run.status.value)
    c = st.columns(4)
    c[0].metric("Tables OK", run.tables_ok)
    c[1].metric("Tables KO", run.tables_failed)
    c[2].metric("Ignorees", run.tables_skipped)
    c[3].metric("Lignes", f"{run.rows_total:_}".replace("_", " "))

    # Progression globale reelle
    if run.tables_total:
        done = run.tables_ok + run.tables_failed + run.tables_skipped
        pct = min(1.0, done / max(1, run.tables_total))
        st.progress(pct, text=f"{done}/{run.tables_total} tables traitees")

    tables = store.list_tables(run.id)
    # Table en cours (si une)
    current = next((t for t in tables if t.status.value == "running"), None)
    if current:
        st.info(
            f":material/sync: Migration en cours : "
            f"`{current.pg_schema}.{current.pg_table}` ({current.rows_copied:_} "
            f"lignes transferees)".replace("_", " ")
        )

    # Dernier message d'erreur
    recent_error = next(
        (t.error for t in sorted(tables, key=lambda x: x.finished_at or "",
                                  reverse=True)
         if t.status.value == "failed" and t.error), None,
    )
    if recent_error:
        st.caption(f":material/error: Derniere erreur : {recent_error[:150]}")

    df = pd.DataFrame([
        {
            "id": t.id,
            "Table": f"{t.pg_schema}.{t.pg_table}",
            "Cible": f"{t.ch_database}.{t.ch_table}",
            "Statut": t.status.value,
            "Lignes copiees": t.rows_copied,
            "Est.": t.rows_est,
            "Debut": t.started_at or "",
            "Fin": t.finished_at or "",
            "Erreur": (t.error or "")[:80],
        }
        for t in tables
    ])
    st.dataframe(df, hide_index=True, width="stretch")

    # Actions : annuler / reprendre
    if run.status == SchemaRunStatus.running:
        if st.button(":material/cancel: Demander l'annulation",
                     key=f"cancel_{run.id}"):
            store.request_cancel(run.id)
            st.info(
                "Annulation demandee. L'arret aura lieu apres la table en cours."
            )
    elif run.status in (SchemaRunStatus.failed, SchemaRunStatus.cancelled,
                        SchemaRunStatus.paused,
                        SchemaRunStatus.completed_with_errors):
        if st.button(":material/replay: Reprendre les tables non terminees",
                     key=f"resume_{run.id}"):
            _resume_run(run)


def _pretty_status(status: SchemaRunStatus) -> str:
    return {
        SchemaRunStatus.pending: "En attente",
        SchemaRunStatus.running: "En cours",
        SchemaRunStatus.completed: "Terminee",
        SchemaRunStatus.completed_with_errors: "Terminee (avec erreurs)",
        SchemaRunStatus.ok: "Terminee",                 # legacy -> affiche "Terminee"
        SchemaRunStatus.failed: "Echec",
        SchemaRunStatus.cancelled: "Annulee",
        SchemaRunStatus.paused: "En pause",
    }.get(status, status.value)


def _resume_run(run) -> None:
    store = _store()
    cfg = _effective_pg_settings()
    pg = PostgresConnector(cfg)
    ch = make_client(settings.clickhouse)
    mig = SchemaMigrator(pg, ch, store, settings.migration.state_db_path)
    plan = SchemaMigrationPlan(
        pg_schema=run.pg_schema, ch_database=run.ch_database,
        strategy=run.strategy,
    )
    with st.spinner(f"Reprise du run #{run.id}..."):
        report = mig.resume_run(run.id, plan)
    if report.status == SchemaRunStatus.ok:
        st.success(f"Run #{report.run_id} termine : {report.tables_ok} tables OK.")
    else:
        st.warning(f"Run #{report.run_id} statut final {report.status.value} : "
                   f"{report.tables_ok} OK, {report.tables_failed} KO.")


# ---------- onglet 3 : historique ----------

def _tab_history() -> None:
    store = _store()
    runs = store.list_runs(limit=100)
    if not runs:
        st.info("Aucun historique.")
        return
    df = pd.DataFrame([
        {
            "id": r.id,
            "Schema": r.pg_schema,
            "CH DB": r.ch_database,
            "Strategie": r.strategy.value,
            "Statut": r.status.value,
            "Debut": r.started_at,
            "Fin": r.finished_at or "",
            "Tables OK": r.tables_ok,
            "Tables KO": r.tables_failed,
            "Lignes": r.rows_total,
        }
        for r in runs
    ])
    st.dataframe(df, hide_index=True, width="stretch")
    st.download_button(
        label=":material/download: Exporter l'historique (CSV)",
        data=df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
        file_name="geocube_schema_migrations.csv",
        mime="text/csv",
    )
