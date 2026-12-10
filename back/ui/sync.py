"""Page Streamlit « Surveillance et synchronisation PostgreSQL -> ClickHouse ».

3 onglets :
- Tables surveillees : liste + ajout + suppression + bouton Verifier
- Synchronisation : lancement incremental ou full_refresh (confirmation)
- Historique : derniers sync_runs

Les resultats de check (ChangeReport) sont stockes en session_state pour
qu'un clic sur « Synchroniser » utilise bien le dernier diagnostic.
"""
from __future__ import annotations

from dataclasses import asdict

import pandas as pd
import streamlit as st

from config.logging import get_logger
from config.settings import PostgresSettings, is_demo_mode, settings
from core.cdc import ChangeReport, make_strategy
from core.clickhouse_connector import make_client
from core.loader import sanitize_ch_identifier
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer
from core.sync_manager import HARD_SYNC_MAX_ROWS, SyncManager
from metadata.sync_state import (
    CdcStrategy,
    SyncStateStore,
    WatchStatus,
)
from ui._assets import page_header

logger = get_logger(__name__)


def _effective_pg_settings() -> PostgresSettings:
    override = st.session_state.get("_pg_override")
    return override if isinstance(override, PostgresSettings) else settings.postgres


def _store() -> SyncStateStore:
    return SyncStateStore(settings.migration.state_db_path)


def render() -> None:
    page_header("migration.png", "Surveillance et synchronisation",
                alt="Icone surveillance CDC")
    st.caption(
        "Detecte les modifications dans PostgreSQL et synchronise vers ClickHouse "
        "(pull, lecture seule sur PG). Les strategies disponibles : updated_at, "
        "full_refresh (< 5 M lignes), structural_only."
    )

    cfg = _effective_pg_settings()
    if not cfg.is_configured():
        st.warning(
            "Aucune connexion PostgreSQL configuree. Rendez-vous sur **Connexions** "
            "pour renseigner l'acces a GeoCube.",
            icon=":material/link_off:",
        )
        return

    tabs = st.tabs(["Tables surveillees", "Synchronisation", "Historique"])
    with tabs[0]:
        _tab_watched()
    with tabs[1]:
        _tab_sync()
    with tabs[2]:
        _tab_history()


# ---------- onglet 1 : tables surveillees ----------

def _tab_watched() -> None:
    store = _store()
    cfg = _effective_pg_settings()

    # --- liste ---
    watched_list = store.list_watched()
    if watched_list:
        df = pd.DataFrame([
            {
                "id": w.id,
                "Schema": w.pg_schema, "Table": w.pg_table,
                "Strategie": w.strategy.value,
                "Cle": w.key_column or "",
                "Cursor": (w.cursor_value or "")[:60],
                "Dernier check": w.last_checked_at or "",
                "Dernier sync": w.last_synced_at or "",
                "Statut": w.status.value,
            }
            for w in watched_list
        ])
        st.dataframe(df, hide_index=True, width="stretch")

        # suppression
        choices = [f"#{w.id} {w.pg_schema}.{w.pg_table}" for w in watched_list]
        to_remove = st.selectbox(
            "Supprimer une table surveillee",
            options=["(aucune)"] + choices,
        )
        if to_remove != "(aucune)" and st.button(
            "Supprimer", type="secondary", key="rm_watched",
        ):
            wid = int(to_remove.split()[0][1:])  # "#12 ..." -> 12
            store.remove_watched(wid)
            st.success(f"Table {to_remove} supprimee de la surveillance.")
            st.rerun()
    else:
        st.info("Aucune table surveillee pour le moment. Ajoutez-en une ci-dessous.")

    # --- ajout ---
    st.divider()
    st.subheader("Ajouter une table a surveiller")
    pg_connector = PostgresConnector(cfg)
    analyzer = SchemaAnalyzer(pg_connector)
    try:
        schemas = analyzer.list_schemas()
    except Exception as exc:
        st.error(f"Impossible de lister les schemas : {exc}")
        return
    if not schemas:
        st.info("Aucun schema utilisateur accessible.")
        return

    c1, c2 = st.columns(2)
    sel_schema = c1.selectbox("Schema", schemas)
    try:
        tables = analyzer.list_tables(sel_schema)
    except Exception as exc:
        st.error(f"Impossible de lister les tables : {exc}")
        return
    rel = [t for t in tables if t.kind in ("r", "p")]
    if not rel:
        st.info("Aucune table dans ce schema.")
        return
    sel_table = c2.selectbox("Table", [t.name for t in rel])

    c3, c4 = st.columns(2)
    strategy_label = c3.selectbox(
        "Strategie CDC",
        options=[
            "updated_at (necessite une colonne monotone)",
            "full_refresh (table < 5M lignes)",
            "structural_only (DDL uniquement)",
        ],
    )
    strategy = {
        "updated_at (necessite une colonne monotone)": CdcStrategy.updated_at,
        "full_refresh (table < 5M lignes)": CdcStrategy.full_refresh,
        "structural_only (DDL uniquement)": CdcStrategy.structural_only,
    }[strategy_label]

    key_column = c4.text_input(
        "Colonne cle (si updated_at)", value="",
        help="Colonne monotone (timestamp ou entier) utilisee pour detecter "
             "les lignes nouvelles ou modifiees.",
        disabled=strategy != CdcStrategy.updated_at,
    )

    # Defaut : base CH = nom du schema PG (preserve l'organisation par schema).
    default_ch_db = sanitize_ch_identifier(sel_schema, fallback=settings.clickhouse.database)
    ch_db = st.text_input(
        "Base cible CH",
        value=default_ch_db,
        key=f"sync_ch_db::{sel_schema}",
        help=(
            "Par defaut, la base porte le nom du schema PG. La base est creee "
            "cote ClickHouse si elle n'existe pas."
        ),
    )
    ch_tb = st.text_input("Table cible CH", value=sel_table)

    if st.button("Ajouter a la surveillance", type="primary"):
        try:
            w = store.add_watched_table(
                pg_schema=sel_schema, pg_table=sel_table,
                ch_database=ch_db.strip() or default_ch_db,
                ch_table=ch_tb.strip() or sel_table,
                strategy=strategy,
                key_column=key_column.strip() or None,
            )
            st.success(f"Table {sel_schema}.{sel_table} surveillee (#{w.id}).")
            st.rerun()
        except Exception as exc:
            st.error(f"Ajout echoue : {exc}")


# ---------- onglet 2 : synchronisation ----------

def _tab_sync() -> None:
    store = _store()
    cfg = _effective_pg_settings()
    watched_list = store.list_watched()
    if not watched_list:
        st.info("Ajoutez d'abord une table dans l'onglet precedent.")
        return

    labels = {w.id: f"#{w.id} {w.pg_schema}.{w.pg_table} ({w.strategy.value})"
              for w in watched_list}
    wid = st.selectbox("Table", list(labels.keys()), format_func=lambda x: labels[x])
    w = store.get_watched_id_cache(wid, watched_list)
    if w is None:
        return

    st.write(f"Strategie : **{w.strategy.value}**, cursor : `{w.cursor_value or '—'}`")

    # --- bouton verifier ---
    if st.button(":material/visibility: Verifier les modifications"):
        pg = PostgresConnector(cfg)
        strat = make_strategy(w, pg, store)
        with st.spinner("Verification en cours..."):
            report = strat.detect_changes(w)
        st.session_state[f"_change_report_{w.id}"] = asdict(report)
        _render_report(report)
    elif st.session_state.get(f"_change_report_{w.id}"):
        report_dict = st.session_state[f"_change_report_{w.id}"]
        _render_report_from_dict(report_dict)

    st.divider()

    # --- parametres de sync ---
    st.subheader("Lancer la synchronisation")
    demo = is_demo_mode()
    if demo:
        st.info("Mode demonstration : la synchronisation est desactivee.",
                icon=":material/visibility:")

    if w.strategy == CdcStrategy.updated_at:
        c1, c2 = st.columns(2)
        batch = c1.number_input(
            "Taille du lot", min_value=100, max_value=500_000,
            value=10_000, step=500,
        )
        max_rows = c2.number_input(
            "Plafond de lignes", min_value=100, max_value=HARD_SYNC_MAX_ROWS,
            value=100_000, step=10_000,
        )
        if st.button("Synchroniser (incremental)", type="primary", disabled=demo):
            _run_sync_incremental(w, batch, max_rows)

    elif w.strategy == CdcStrategy.full_refresh:
        st.warning(
            f"Full refresh : la table CH `{w.ch_database}.{w.ch_table}` sera "
            "**videe puis rechargee**. Pour confirmer, tapez le nom exact "
            f"de la table source : `{w.pg_schema}.{w.pg_table}`",
            icon=":material/warning:",
        )
        token = st.text_input("Confirmation", key=f"token_{w.id}")
        if st.button(
            "Synchroniser (FULL REFRESH)",
            type="primary",
            disabled=demo or token != f"{w.pg_schema}.{w.pg_table}",
        ):
            _run_sync_full(w, token)
    else:
        st.info(
            "Strategie `structural_only` : seule la detection DDL est disponible. "
            "Les lignes ne sont pas synchronisees automatiquement.",
        )


def _render_report(report) -> None:
    _render_report_from_dict(asdict(report))


def _render_report_from_dict(d: dict) -> None:
    kind = d.get("kind", "unknown")
    if kind == "none":
        st.success("Aucun changement detecte.", icon=":material/check_circle:")
    elif kind == "unknown":
        st.warning(d.get("details", "Resultat indetermine."),
                   icon=":material/help:")
    else:
        st.info(
            f"Changement de type **{kind}** : {d.get('details') or '(pas de details)'}",
            icon=":material/info:",
        )
    if d.get("rows_added_est"):
        st.caption(f"Lignes concernees (estime) : {d['rows_added_est']:,}".replace(",", " "))
    diff = d.get("structural_diff")
    if diff:
        with st.expander("Diff DDL", expanded=False):
            st.json(diff)


def _run_sync_incremental(watched, batch: int, max_rows: int) -> None:
    cfg = _effective_pg_settings()
    pg = PostgresConnector(cfg)
    ch = make_client(settings.clickhouse)
    store = _store()
    mgr = SyncManager(pg, ch, store)

    progress = st.progress(0.0, text="Preparation...")
    rows_box = st.empty()

    def _cb(total: int, batches: int):
        pct = min(1.0, total / max(1, max_rows))
        progress.progress(pct, text=f"{batches} lot(s)")
        rows_box.info(f"{total:_} ligne(s) inseree(s)".replace("_", " "))

    with st.spinner("Synchronisation en cours..."):
        report = mgr.run_incremental(
            watched, batch_size=int(batch), max_rows=int(max_rows), progress_cb=_cb,
        )
    if report.status.value == "ok":
        st.success(
            f"Synchro OK : {report.rows_inserted:_} lignes inserees (run #{report.run_id})."
            .replace("_", " "),
            icon=":material/check_circle:",
        )
    else:
        st.error(f"Synchro echouee (run #{report.run_id}) : {report.error}",
                 icon=":material/error:")


def _run_sync_full(watched, token: str) -> None:
    cfg = _effective_pg_settings()
    pg = PostgresConnector(cfg)
    ch = make_client(settings.clickhouse)
    store = _store()
    mgr = SyncManager(pg, ch, store)

    progress = st.progress(0.0, text="Full refresh en cours...")
    rows_box = st.empty()

    def _cb(total: int, batches: int):
        progress.progress(min(1.0, total / 1_000_000), text=f"{batches} lot(s)")
        rows_box.info(f"{total:_} lignes rechargees".replace("_", " "))

    try:
        with st.spinner("TRUNCATE + reload..."):
            report = mgr.run_full_refresh(
                watched, confirmation_token=token, progress_cb=_cb,
            )
    except PermissionError as exc:
        st.error(str(exc), icon=":material/block:")
        return
    if report.status.value == "ok":
        st.success(
            f"Full refresh OK : {report.rows_inserted:_} lignes "
            f"(run #{report.run_id}).".replace("_", " "),
            icon=":material/check_circle:",
        )
    else:
        st.error(f"Full refresh echoue : {report.error}", icon=":material/error:")


# ---------- onglet 3 : historique ----------

def _tab_history() -> None:
    store = _store()
    watched_list = store.list_watched()
    if not watched_list:
        st.info("Aucune table surveillee, pas d'historique.")
        return

    labels = {w.id: f"#{w.id} {w.pg_schema}.{w.pg_table}" for w in watched_list}
    wid = st.selectbox(
        "Table", list(labels.keys()), format_func=lambda x: labels[x],
        key="hist_watched",
    )
    runs = store.list_sync_runs(wid, limit=50)
    if not runs:
        st.info("Aucune synchronisation executee pour cette table.")
        return
    df = pd.DataFrame([
        {
            "id": r.id,
            "Debut": r.started_at,
            "Fin": r.finished_at or "",
            "Statut": r.status.value,
            "Inserees": r.rows_inserted,
            "MaJ": r.rows_updated,
            "Suppr.": r.rows_deleted,
            "Erreur": (r.error or "")[:80],
        }
        for r in runs
    ])
    st.dataframe(df, hide_index=True, width="stretch")

    st.download_button(
        label=":material/download: Exporter (CSV)",
        data=df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
        file_name=f"geocube_sync_history_{wid}.csv",
        mime="text/csv",
    )


# ---------- helper manquant dans SyncStateStore (helper local) ----------

def _get_watched_from_list(wid: int, watched_list):
    for w in watched_list:
        if w.id == wid:
            return w
    return None


# patch minimaliste pour eviter de modifier SyncStateStore maintenant
from metadata.sync_state import SyncStateStore as _S
_S.get_watched_id_cache = lambda self, wid, lst: _get_watched_from_list(wid, lst)  # type: ignore[attr-defined]
