"""Page Explorateur : parcourir les schemas, tables et colonnes GeoCube.

Inclut la correspondance preliminaire des types PostgreSQL vers ClickHouse
et la generation d'un DDL `CREATE TABLE` propose pour revue.
"""
from __future__ import annotations

import humanize
import pandas as pd
import streamlit as st

from config.logging import get_logger
from config.settings import PostgresSettings, settings
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer, TableDetails, TableInfo
from core.type_mapper import ChTypeMapping, generate_create_table_ddl, map_column
from ui._assets import page_header

logger = get_logger(__name__)

_KIND_LABELS = {
    "r": "table",
    "p": "table partitionnee",
    "m": "vue materialisee",
    "v": "vue",
    "f": "foreign table",
}


def _effective_pg_settings() -> PostgresSettings:
    """Retourne la config PG active : override de session ou .env."""
    override = st.session_state.get("_pg_override")
    return override if isinstance(override, PostgresSettings) else settings.postgres


@st.cache_data(ttl=120, show_spinner=False)
def _cached_schemas(pg_signature: str) -> list[str]:
    _ = pg_signature  # cle de cache uniquement
    cfg = _effective_pg_settings()
    return SchemaAnalyzer(PostgresConnector(cfg)).list_schemas()


@st.cache_data(ttl=120, show_spinner=False)
def _cached_tables(pg_signature: str, schema: str) -> list[TableInfo]:
    _ = pg_signature
    cfg = _effective_pg_settings()
    return SchemaAnalyzer(PostgresConnector(cfg)).list_tables(schema)


@st.cache_data(ttl=120, show_spinner=False)
def _cached_details(pg_signature: str, schema: str, table: str) -> TableDetails:
    _ = pg_signature
    cfg = _effective_pg_settings()
    analyzer = SchemaAnalyzer(PostgresConnector(cfg))
    analyzer.check_extensions()
    return analyzer.describe_table(schema, table)


def _pg_signature(cfg: PostgresSettings) -> str:
    """Cle de cache stable incluant hote/port/base/user (pas le mdp)."""
    return f"{cfg.host}:{cfg.port}/{cfg.database}?u={cfg.user}"


def _render_table_list(tables: list[TableInfo], schema: str) -> list[TableInfo]:
    """Affiche la liste des tables avec recherche + filtre taille + export CSV.

    Retourne la liste filtree (utile pour la selection "Explorer une table" en aval).
    """
    if not tables:
        st.info("Aucune table dans ce schema.")
        return []

    # Controles de filtrage (persistent entre reruns via session_state keys).
    ctrl_cols = st.columns([3, 2, 2])
    search = ctrl_cols[0].text_input(
        "Rechercher",
        value="",
        key=f"explorer_search_{schema}",
        placeholder="Nom de table ou de colonne ...",
        help="Filtre sur le nom de la table. Insensible a la casse.",
    )
    size_label = ctrl_cols[1].selectbox(
        "Taille minimale",
        options=["aucun filtre", "> 1 MiB", "> 100 MiB", "> 1 GiB", "> 10 GiB"],
        index=0,
        key=f"explorer_size_{schema}",
    )
    pk_only = ctrl_cols[2].toggle(
        "PK requise",
        value=False,
        key=f"explorer_pk_{schema}",
        help="N'afficher que les tables avec cle primaire.",
    )

    size_floor = {
        "aucun filtre": 0,
        "> 1 MiB": 1 * 1024 ** 2,
        "> 100 MiB": 100 * 1024 ** 2,
        "> 1 GiB": 1 * 1024 ** 3,
        "> 10 GiB": 10 * 1024 ** 3,
    }[size_label]

    needle = search.strip().lower()
    filtered = [
        t for t in tables
        if (not needle or needle in t.name.lower())
        and (t.total_size_bytes or 0) >= size_floor
        and (not pk_only or t.has_primary_key)
    ]
    st.caption(f"{len(filtered)} / {len(tables)} tables affichees")

    rows = [
        {
            "Nom": t.name,
            "Type": _KIND_LABELS.get(t.kind, t.kind),
            "Lignes (est.)": t.estimated_rows,
            "Taille totale": humanize.naturalsize(t.total_size_bytes or 0, binary=True),
            "Octets": t.total_size_bytes or 0,
            "PK": "oui" if t.has_primary_key else "non",
            "Geom": "oui" if t.has_geometry else "",
            "Raster": "oui" if t.has_raster else "",
            "Commentaire": t.comment or "",
        }
        for t in filtered
    ]
    df = pd.DataFrame(rows)
    if df.empty:
        st.warning("Aucune table ne correspond aux filtres.")
    else:
        display_df = df.drop(columns=["Octets"])
        st.dataframe(
            display_df,
            hide_index=True,
            width="stretch",
            column_config={
                "Lignes (est.)": st.column_config.NumberColumn(format="%d"),
            },
        )
        # Export CSV des metadonnees (sans contenu de donnees, aucun risque).
        st.download_button(
            label=":material/download: Exporter les metadonnees (CSV)",
            data=df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
            file_name=f"geocube_{schema}_tables.csv",
            mime="text/csv",
            key=f"explorer_export_{schema}",
        )
    return filtered


def _render_column_mapping(details: TableDetails) -> list[ChTypeMapping]:
    mappings: list[ChTypeMapping] = [map_column(c.column) for c in details.columns]
    rows = []
    for col, mapping in zip(details.columns, mappings, strict=True):
        rows.append(
            {
                "Ordre": None,  # rempli apres via index
                "Colonne": col.column.name,
                "Type PG": mapping.pg_type,
                "Nullable": "oui" if col.column.is_nullable else "non",
                "Type ClickHouse propose": mapping.ch_type,
                "Revue ?": "⚠️" if mapping.needs_review else "",
                "PK": "🔑" if col.is_primary_key else "",
                "FK": "🔗" if col.is_foreign_key else "",
                "Defaut": col.default or "",
                "Commentaire": col.comment or "",
                "Notes mapping": " · ".join(mapping.notes),
            }
        )
    for i, r in enumerate(rows, start=1):
        r["Ordre"] = i

    df = pd.DataFrame(rows)
    st.dataframe(df, hide_index=True, width="stretch")
    return mappings


def _render_sample(details: TableDetails) -> None:
    schema = details.info.schema
    table = details.info.name
    key_prefix = f"sample_{schema}_{table}"
    if st.button("Charger un echantillon (10 lignes)", key=f"{key_prefix}_btn"):
        with st.spinner("Lecture de l'echantillon..."):
            cfg = _effective_pg_settings()
            analyzer = SchemaAnalyzer(PostgresConnector(cfg))
            analyzer.check_extensions()
            try:
                rows = analyzer.sample_rows(schema, table, limit=10)
            except Exception as exc:
                st.error(f"Impossible de lire l'echantillon : {exc}")
                logger.warning("sample_failed", schema=schema, table=table, error=str(exc))
                return
        if not rows:
            st.info("La table est vide.")
            return
        df = pd.DataFrame(rows)
        st.dataframe(df, hide_index=True, width="stretch")


def _render_ddl(details: TableDetails, mappings: list[ChTypeMapping]) -> None:
    srid_map = {g.column: g.srid for g in details.geometry_columns}
    ddl = generate_create_table_ddl(
        database=settings.clickhouse.database,
        table_name=details.info.name,
        mappings=mappings,
        primary_key_columns=details.primary_key_columns,
        include_srid_columns=srid_map,
    )
    st.code(ddl, language="sql")
    if any(m.needs_review for m in mappings):
        st.warning(
            "Au moins une colonne necessite une revue humaine (voir colonne « Revue ? »). "
            "Ne pas executer ce DDL tel quel."
        )


def _render_geometry_and_raster(details: TableDetails) -> None:
    if details.geometry_columns:
        st.markdown("**Colonnes geometriques**")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Colonne": g.column,
                        "Type geom.": g.type,
                        "SRID": g.srid,
                        "Dimension": g.dimension,
                    }
                    for g in details.geometry_columns
                ]
            ),
            hide_index=True,
            width="stretch",
        )
    if details.raster_columns:
        st.markdown("**Colonnes raster** — ces donnees ne seront pas migrees en ClickHouse.")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Colonne": r.column,
                        "SRID": r.srid,
                        "Bandes": r.num_bands,
                        "Types de pixels": ", ".join(r.pixel_types),
                        "Stockage externe": "oui" if r.out_db else "non",
                    }
                    for r in details.raster_columns
                ]
            ),
            hide_index=True,
            width="stretch",
        )
        st.info(
            "Strategie recommandee : export GeoTIFF sur disque + table ClickHouse "
            "de metadonnees (SRID, bbox, chemin, hash)."
        )


def _render_indexes_and_fks(details: TableDetails) -> None:
    if details.indexes:
        with st.expander(f"Indexes ({len(details.indexes)})", expanded=False):
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Nom": i.name,
                            "Primaire": "oui" if i.is_primary else "",
                            "Unique": "oui" if i.is_unique else "",
                            "Definition": i.definition,
                        }
                        for i in details.indexes
                    ]
                ),
                hide_index=True,
                width="stretch",
            )
    if details.foreign_keys:
        with st.expander(f"Cles etrangeres ({len(details.foreign_keys)})", expanded=False):
            for fk in details.foreign_keys:
                st.code(f"{fk.name}: {fk.definition}", language="sql")


def render() -> None:
    page_header("explorateur.png", "Explorateur GeoCube", alt="Icone explorateur de schemas")
    st.caption(
        "Parcourez les schemas et tables accessibles. Les volumes sont des estimations "
        "(pg_class.reltuples) : aucun COUNT(*) exhaustif n'est execute."
    )

    cfg = _effective_pg_settings()
    if not cfg.is_configured():
        st.warning(
            "Aucune connexion PostgreSQL configuree. "
            "Allez sur la page **Connexions** pour renseigner l'acces a GeoCube."
        )
        return

    signature = _pg_signature(cfg)
    st.caption(f"Base active : `{cfg.user}@{cfg.host}:{cfg.port}/{cfg.database}`")

    col_reload, _ = st.columns([1, 6])
    if col_reload.button("Rafraichir", help="Vide le cache et re-interroge PostgreSQL"):
        _cached_schemas.clear()
        _cached_tables.clear()
        _cached_details.clear()
        st.rerun()

    # --- selection du schema ---
    try:
        schemas = _cached_schemas(signature)
    except Exception as exc:
        st.error(f"Impossible de lister les schemas : {exc}")
        logger.warning("list_schemas_failed", error=str(exc))
        return

    if not schemas:
        st.info("Aucun schema utilisateur accessible.")
        return

    default_index = schemas.index(cfg.schema_name) if cfg.schema_name in schemas else 0
    schema = st.selectbox("Schema", schemas, index=default_index, key="explorer_schema")

    # --- liste des tables ---
    with st.spinner("Chargement des tables..."):
        try:
            tables = _cached_tables(signature, schema)
        except Exception as exc:
            st.error(f"Impossible de lister les tables : {exc}")
            logger.warning("list_tables_failed", schema=schema, error=str(exc))
            return

    st.subheader(f"Tables du schema « {schema} » ({len(tables)})")
    _render_table_list(tables, schema)

    if not tables:
        return

    # --- selection d'une table pour detail ---
    st.divider()
    table_names = [t.name for t in tables]
    selected = st.selectbox(
        "Explorer une table en detail", table_names, key="explorer_table_detail"
    )
    if not selected:
        return

    with st.spinner("Introspection de la table..."):
        try:
            details = _cached_details(signature, schema, selected)
        except Exception as exc:
            st.error(f"Impossible d'introspecter la table : {exc}")
            logger.warning(
                "describe_table_failed", schema=schema, table=selected, error=str(exc)
            )
            return

    header_cols = st.columns(4)
    header_cols[0].metric("Lignes (est.)", f"{details.info.estimated_rows:,}".replace(",", " "))
    header_cols[1].metric(
        "Taille totale",
        humanize.naturalsize(details.info.total_size_bytes or 0, binary=True),
    )
    header_cols[2].metric("Colonnes", len(details.columns))
    header_cols[3].metric(
        "Cle primaire", ", ".join(details.primary_key_columns) if details.primary_key_columns else "—"
    )

    if details.info.comment:
        st.caption(f"Commentaire PG : {details.info.comment}")

    tab_map, tab_geom, tab_sample, tab_ddl = st.tabs(
        ["Colonnes & mapping", "Geometries / Rasters", "Echantillon", "DDL ClickHouse propose"]
    )

    with tab_map:
        mappings = _render_column_mapping(details)
        _render_indexes_and_fks(details)

    with tab_geom:
        if not details.geometry_columns and not details.raster_columns:
            st.info("Aucune colonne geospatiale sur cette table.")
        else:
            _render_geometry_and_raster(details)

    with tab_sample:
        st.caption("Les geometries sont transformees en WKT (ST_AsEWKT) pour l'affichage.")
        _render_sample(details)

    with tab_ddl:
        _render_ddl(details, mappings)
