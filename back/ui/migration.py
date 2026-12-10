"""Page Migration : POC Phase 4.

Permet a l'operateur :
 1. de choisir une table source (schema PG + nom)
 2. de definir une cle de pagination stable (recommande : PK integer)
 3. de fixer un plafond de lignes (garde-fou obligatoire)
 4. d'executer la migration par lots avec barre de progression
 5. de consulter l'etat SQLite (reprise automatique au prochain run)
 6. de valider la coherence source vs cible sur l'intervalle migre

Aucune ecriture n'est faite sur la source. Aucun DROP automatique.
TRUNCATE de la cible disponible uniquement par case a cocher explicite.
"""
from __future__ import annotations

import time
from dataclasses import asdict

import pandas as pd
import streamlit as st

from config.logging import get_logger
from config.settings import ClickHouseMode, PostgresSettings, is_demo_mode, settings
from core.clickhouse_connector import make_client
from core.loader import sanitize_ch_identifier
from core.migration_manager import (
    HARD_MAX_ROWS,
    MigrationManager,
    MigrationPlan,
)
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer
from core.validator import MigrationValidator
from metadata.migration_state import MigrationStateStore
from ui._assets import page_header

logger = get_logger(__name__)


# ----- helpers de session -----

def _effective_pg_settings() -> PostgresSettings:
    override = st.session_state.get("_pg_override")
    return override if isinstance(override, PostgresSettings) else settings.postgres


def _build_components():
    pg_cfg = _effective_pg_settings()
    pg = PostgresConnector(pg_cfg)
    ch = make_client(settings.clickhouse)
    store = MigrationStateStore(settings.migration.state_db_path)
    return pg, ch, store, MigrationManager(pg, ch, store)


# ----- rendu -----

def render() -> None:
    page_header("migration.png", "Migration POC", alt="Icone migration de donnees")
    st.caption(
        "Transfert controle d'une table PostgreSQL vers ClickHouse, par lots, "
        "avec reprise automatique et validation. Geometries et rasters sont "
        "exclus en Phase 4."
    )

    pg_cfg = _effective_pg_settings()
    ch_cfg = settings.clickhouse

    with st.expander("Contexte de connexion", expanded=False):
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**PostgreSQL**")
            st.write({
                "host": pg_cfg.host or "(vide)",
                "database": pg_cfg.database,
                "user": pg_cfg.user or "(vide)",
            })
        with c2:
            st.markdown("**ClickHouse**")
            st.write({
                "mode": ch_cfg.mode.value,
                "host": ch_cfg.host,
                "database": ch_cfg.database,
                "user": ch_cfg.user,
            })

    if not pg_cfg.is_configured():
        st.error(
            "Configuration PostgreSQL incomplete : renseignez PG_HOST, PG_USER, "
            "PG_PASSWORD, PG_DATABASE dans le fichier .env puis redemarrez l'application."
        )
        return

    tabs = st.tabs(["Nouvelle migration", "Historique / reprise", "Validation"])

    with tabs[0]:
        _tab_new_migration()
    with tabs[1]:
        _tab_history()
    with tabs[2]:
        _tab_validation()


# ----- Tab 1 : nouvelle migration -----

def _tab_new_migration() -> None:
    pg, ch, store, manager = _build_components()
    analyzer = SchemaAnalyzer(pg)

    try:
        schemas = analyzer.list_schemas()
    except Exception as exc:
        st.error(f"Impossible de lister les schemas : {exc}")
        return

    if not schemas:
        st.info("Aucun schema utilisateur detecte.")
        return

    schema = st.selectbox("Schema source", schemas, key="mig_schema")
    try:
        tables = analyzer.list_tables(schema)
    except Exception as exc:
        st.error(f"Impossible de lister les tables : {exc}")
        return

    rel_tables = [t for t in tables if t.kind in ("r", "p")]
    if not rel_tables:
        st.info("Aucune table relationnelle dans ce schema.")
        return

    name_to_info = {t.name: t for t in rel_tables}
    choice = st.selectbox(
        "Table source",
        [t.name for t in rel_tables],
        key="mig_table",
        help="Les vues et foreign tables ne sont pas eligibles pour la Phase 4.",
    )
    info = name_to_info[choice]
    _display_table_info(info)

    # Details pour choisir order_by
    try:
        details = analyzer.describe_table(schema, choice)
    except Exception as exc:
        st.error(f"Lecture des colonnes echouee : {exc}")
        return

    pk_cols = details.primary_key_columns
    all_cols = [c.column.name for c in details.columns]
    default_order = pk_cols[0] if pk_cols else all_cols[0]

    order_by = st.selectbox(
        "Colonne de pagination (ORDER BY stable, idealement la cle primaire)",
        all_cols,
        index=all_cols.index(default_order) if default_order in all_cols else 0,
        help=(
            "Utilisee a la fois pour pagineer la lecture PG et pour ORDER BY "
            "cote ClickHouse. Doit etre monotone et stable."
        ),
    )

    ch_cfg = settings.clickhouse
    col1, col2 = st.columns(2)
    with col1:
        batch_size = st.number_input(
            "Taille de lot",
            min_value=100, max_value=200_000,
            value=settings.migration.batch_size_default,
            step=1_000,
        )
    with col2:
        max_rows = st.number_input(
            "Plafond de lignes (OBLIGATOIRE)",
            min_value=100, max_value=HARD_MAX_ROWS,
            value=min(100_000, HARD_MAX_ROWS),
            step=10_000,
            help=(
                f"Garde-fou Phase 4 : jamais plus de {HARD_MAX_ROWS:_} lignes. "
                "Commencez petit et validez avant d'augmenter."
            ),
        )

    # Defaut : nom de la base CH = nom du schema PG selectionne (sanitise).
    # Preserve l'organisation PG -> CH par schema. Editable pour cas d'usage
    # legacy (regroupement dans une base unique).
    default_ch_db = sanitize_ch_identifier(schema, fallback=ch_cfg.database)
    ch_database = st.text_input(
        "Base cible ClickHouse",
        value=default_ch_db,
        key=f"mig_ch_db::{schema}",
        help=(
            "Par defaut, le nom du schema PG est propose. La base sera creee "
            "cote ClickHouse si elle n'existe pas (CREATE DATABASE IF NOT EXISTS)."
        ),
    )
    ch_table = st.text_input("Table cible ClickHouse", value=choice)
    truncate = st.checkbox(
        "TRUNCATE la table cible avant insertion (cote ClickHouse uniquement)",
        value=False,
        help=(
            "Case a cocher explicite. La source PostgreSQL n'est JAMAIS modifiee."
        ),
    )

    # Preview types + colonnes ignorees
    from core.type_mapper import map_column
    geom_names = {g.column for g in details.geometry_columns}
    raster_names = {r.column for r in details.raster_columns}
    ignored = sorted(geom_names | raster_names)
    kept_cols = [c for c in details.columns if c.column.name not in geom_names | raster_names]
    mappings = [map_column(c.column) for c in kept_cols]

    with st.expander(f"Colonnes migrees ({len(mappings)}) / ignorees ({len(ignored)})", expanded=False):
        if ignored:
            st.warning(
                "Phase 4 ignore les colonnes geometriques et raster : "
                + ", ".join(ignored)
            )
        df = pd.DataFrame(
            [{"colonne": m.column, "PG": m.pg_type, "CH": m.ch_type,
              "revue": "oui" if m.needs_review else ""} for m in mappings]
        )
        st.dataframe(df, width="stretch", hide_index=True)

    if ch_cfg.mode == ClickHouseMode.dryrun:
        st.info(
            "ClickHouse en mode **dryrun** : les requetes seront JOURNALISEES "
            "mais rien ne sera ecrit. Pour une insertion reelle, passez "
            "CH_MODE=http dans .env et relancez."
        )

    # Lancement : desactive en mode demo pour empecher toute ecriture.
    demo = is_demo_mode()
    if demo:
        st.info(
            "Le lancement de migration est desactive sur la plateforme de "
            "demonstration. Les connexions reelles ne sont pas joignables "
            "depuis ici.",
            icon=":material/lock:",
        )
    if st.button(
        "Lancer la migration",
        type="primary",
        disabled=demo,
        help=("Desactive en mode demo." if demo else None),
    ):
        plan = MigrationPlan(
            pg_schema=schema,
            pg_table=choice,
            ch_database=ch_database.strip() or ch_cfg.database,
            ch_table=ch_table.strip() or choice,
            order_by=order_by,
            batch_size=int(batch_size),
            max_rows=int(max_rows),
            truncate_before=truncate,
        )
        _run_migration_with_progress(manager, plan, int(max_rows))


def _display_table_info(info) -> None:
    import humanize
    cols = st.columns(4)
    cols[0].metric("Lignes (est.)", f"{info.estimated_rows:_}".replace("_", " "))
    cols[1].metric("Taille totale", humanize.naturalsize(info.total_size_bytes or 0, binary=True))
    cols[2].metric("PK", "oui" if info.has_primary_key else "non")
    cols[3].metric("Geom / Raster",
                   ("geom" if info.has_geometry else "") +
                   ("/raster" if info.has_raster else ""))
    if info.has_geometry or info.has_raster:
        st.warning(
            "Phase 4 : les colonnes geometriques et raster seront ignorees. "
            "Utilisez une table purement relationnelle pour le POC le plus simple."
        )


def _run_migration_with_progress(manager: MigrationManager, plan: MigrationPlan, target_rows: int) -> None:
    progress = st.progress(0, text="Preparation...")
    status_box = st.empty()
    rows_box = st.empty()
    start = time.monotonic()

    def _cb(record, rows_in_batch, rows_copied_total):
        pct = min(1.0, rows_copied_total / max(1, target_rows))
        progress.progress(pct, text=f"Lot termine (+{rows_in_batch} lignes)")
        rows_box.info(
            f"{rows_copied_total:_} / {target_rows:_} lignes copiees "
            f"(derniere cle : {record.checkpoint_key or 'n/a'})".replace("_", " ")
        )

    try:
        report = manager.run(plan, progress_cb=_cb)
    except Exception as exc:
        st.error(f"Migration en erreur : {exc}")
        return

    duration = time.monotonic() - start
    if report.status == "completed":
        status_box.success(
            f"Migration terminee : {report.rows_copied:_} lignes en {report.batches} lots "
            f"({duration:.1f}s).".replace("_", " ")
        )
    else:
        status_box.error(
            f"Migration echouee apres {report.rows_copied:_} lignes : {report.last_error}".replace("_", " ")
        )

    if report.ignored_columns:
        st.warning(
            "Colonnes ignorees (geom/raster) : " + ", ".join(report.ignored_columns)
        )

    st.caption(
        f"Migration id #{report.migration_id} - consultez l'onglet "
        "**Historique / reprise** pour les details."
    )


# ----- Tab 2 : historique -----

def _tab_history() -> None:
    _, _, store, _ = _build_components()
    records = store.list_all()
    if not records:
        st.info("Aucune migration enregistree pour le moment.")
        return

    df = pd.DataFrame([
        {
            "id": r.id,
            "source": f"{r.pg_schema}.{r.pg_table}",
            "cible": f"{r.ch_database}.{r.ch_table}",
            "statut": r.status.value,
            "lignes copiees": r.rows_copied,
            "lot": r.batch_size,
            "demarree": r.started_at or "",
            "terminee": r.finished_at or "",
        }
        for r in records
    ])
    st.dataframe(df, width="stretch", hide_index=True)

    ids = [r.id for r in records]
    selected = st.selectbox("Details d'une migration", ids, format_func=lambda x: f"#{x}")
    if selected is None:
        return

    rec = store.get(selected)
    if rec is None:
        return
    st.json(asdict(rec), expanded=False)

    batches = store.list_batches(selected, limit=200)
    if batches:
        df_b = pd.DataFrame(batches)
        st.caption(f"Derniers lots ({len(batches)})")
        st.dataframe(df_b, width="stretch", hide_index=True)


# ----- Tab 3 : validation -----

def _tab_validation() -> None:
    pg, ch, store, _ = _build_components()
    records = [r for r in store.list_all() if r.status.value in ("completed", "paused", "failed")]
    if not records:
        st.info("Aucune migration a valider pour le moment.")
        return

    labels = {r.id: f"#{r.id} {r.pg_schema}.{r.pg_table} -> {r.ch_database}.{r.ch_table}" for r in records}
    mid = st.selectbox("Migration a valider", list(labels.keys()), format_func=lambda x: labels[x])
    rec = store.get(mid)
    if rec is None:
        return

    analyzer = SchemaAnalyzer(pg)
    try:
        details = analyzer.describe_table(rec.pg_schema, rec.pg_table)
    except Exception as exc:
        st.error(f"Impossible de decrire la table : {exc}")
        return

    numeric_cols = [
        c.column.name for c in details.columns
        if (c.column.udt_name or "").lower() in
           {"int2", "int4", "int8", "float4", "float8", "numeric", "decimal", "money"}
        and c.column.name not in {g.column for g in details.geometry_columns}
    ]
    chosen = st.multiselect(
        "Colonnes numeriques a comparer (min/max/sum)",
        numeric_cols, default=numeric_cols[:3],
    )

    sample_size = st.number_input("Taille de l'echantillon (lignes)", 0, 100, 10)
    if st.button("Lancer la validation"):
        with st.spinner("Comparaison en cours..."):
            sample_keys = _pick_sample_keys(pg, rec, sample_size) if sample_size else []
            validator = MigrationValidator(pg, ch)
            try:
                report = validator.validate(
                    pg_schema=rec.pg_schema,
                    pg_table=rec.pg_table,
                    ch_database=rec.ch_database,
                    ch_table=rec.ch_table,
                    order_by=rec.order_by or details.primary_key_columns[0],
                    max_key=rec.checkpoint_key,
                    numeric_columns=chosen,
                    sample_keys=sample_keys,
                )
            except Exception as exc:
                st.error(f"Validation KO : {exc}")
                return

        st.caption(f"Portee comparee : {report.pg_scope_sql}")
        c1, c2, c3 = st.columns(3)
        c1.metric("PG COUNT(*)", f"{report.count.pg_count:_}".replace("_", " "))
        c2.metric("CH COUNT(*)", f"{report.count.ch_count:_}".replace("_", " "))
        c3.metric("Egalite", "OK" if report.count.ok else "KO")

        if report.stats:
            st.dataframe(
                pd.DataFrame([
                    {
                        "colonne": s.column, "pg_min": s.pg_min, "ch_min": s.ch_min,
                        "pg_max": s.pg_max, "ch_max": s.ch_max,
                        "pg_sum": s.pg_sum, "ch_sum": s.ch_sum,
                        "ok": s.ok,
                    } for s in report.stats
                ]),
                width="stretch", hide_index=True,
            )

        if report.sample_diffs:
            st.error(f"{len(report.sample_diffs)} divergences dans l'echantillon :")
            st.dataframe(
                pd.DataFrame([asdict(d) for d in report.sample_diffs]),
                width="stretch", hide_index=True,
            )
        else:
            st.success("Echantillon : aucune divergence detectee." if sample_keys else "")

        # Telechargement du rapport de validation en CSV (toujours propose).
        report_rows = [
            {"section": "portee", "key": "clause", "value": report.pg_scope_sql},
            {"section": "count", "key": "pg", "value": report.count.pg_count},
            {"section": "count", "key": "ch", "value": report.count.ch_count},
            {"section": "count", "key": "egal", "value": report.count.ok},
        ]
        for s in report.stats:
            for k, v in (("min_pg", s.pg_min), ("min_ch", s.ch_min),
                         ("max_pg", s.pg_max), ("max_ch", s.ch_max),
                         ("sum_pg", s.pg_sum), ("sum_ch", s.ch_sum),
                         ("ok", s.ok)):
                report_rows.append({"section": f"stat.{s.column}", "key": k, "value": v})
        for d in report.sample_diffs:
            report_rows.append({
                "section": "sample_diff", "key": f"{d.key}.{d.column}",
                "value": f"pg={d.pg_value} ch={d.ch_value}",
            })
        csv_bytes = pd.DataFrame(report_rows).to_csv(
            index=False, encoding="utf-8-sig",
        ).encode("utf-8-sig")
        st.download_button(
            label=":material/download: Telecharger le rapport (CSV)",
            data=csv_bytes,
            file_name=f"geocube_validation_{rec.pg_schema}_{rec.pg_table}.csv",
            mime="text/csv",
            key="validation_export",
        )


def _pick_sample_keys(pg: PostgresConnector, rec, n: int) -> list:
    """Echantillonne n cles aleatoires dans la plage migree."""
    from psycopg import sql
    order_by = rec.order_by
    if not order_by:
        return []
    where = sql.SQL("")
    params: tuple = ()
    if rec.checkpoint_key is not None:
        where = sql.SQL("WHERE {c} <= %s").format(c=sql.Identifier(order_by))
        params = (rec.checkpoint_key,)
    q = sql.SQL(
        "SELECT {c} AS k FROM {s}.{t} {w} ORDER BY random() LIMIT %s"
    ).format(
        c=sql.Identifier(order_by),
        s=sql.Identifier(rec.pg_schema),
        t=sql.Identifier(rec.pg_table),
        w=where,
    )
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(q, params + (n,))
        return [r["k"] for r in cur.fetchall()]
