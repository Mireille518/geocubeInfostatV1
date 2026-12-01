"""Introspection d'une base PostgreSQL/PostGIS.

Fournit la decouverte des schemas, tables, colonnes, cles et objets
geospatiaux sans lancer de comptage exhaustif couteux. Toutes les
requetes sont parametrees et s'executent dans une session READ ONLY
ouverte par PostgresConnector.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from config.logging import get_logger
from core.postgres_connector import PostgresConnector
from core.type_mapper import PgColumn

logger = get_logger(__name__)


@dataclass(frozen=True)
class TableInfo:
    schema: str
    name: str
    kind: str                      # 'r' table, 'p' partitionnee, 'm' matview, 'v' view, 'f' foreign
    estimated_rows: int
    total_size_bytes: int | None
    table_size_bytes: int | None
    has_primary_key: bool
    has_geometry: bool
    has_raster: bool
    comment: str | None


@dataclass(frozen=True)
class ColumnInfo:
    column: PgColumn
    default: str | None
    is_primary_key: bool
    is_foreign_key: bool
    comment: str | None


@dataclass(frozen=True)
class IndexInfo:
    name: str
    definition: str
    is_primary: bool
    is_unique: bool


@dataclass(frozen=True)
class ForeignKeyInfo:
    name: str
    definition: str


@dataclass(frozen=True)
class GeometryColumn:
    schema: str
    table: str
    column: str
    type: str                      # 'POINT', 'POLYGON', 'MULTIPOLYGON', 'GEOMETRY', ...
    srid: int
    dimension: int


@dataclass(frozen=True)
class RasterColumn:
    schema: str
    table: str
    column: str
    srid: int | None
    num_bands: int | None
    pixel_types: list[str] = field(default_factory=list)
    out_db: bool = False


@dataclass(frozen=True)
class TableDetails:
    info: TableInfo
    columns: list[ColumnInfo]
    indexes: list[IndexInfo]
    foreign_keys: list[ForeignKeyInfo]
    primary_key_columns: list[str]
    geometry_columns: list[GeometryColumn]
    raster_columns: list[RasterColumn]


class SchemaAnalyzer:
    """Interroge PostgreSQL pour decrire bases, schemas et tables."""

    # Doit etre une LISTE pour que psycopg3 l'adapte en array PG (text[]).
    # Un tuple serait vu comme un record composite (ROW(...)), incompatible
    # avec ANY(%s). Garde cette propriete en tete si tu ajoutes des entrees.
    _SYSTEM_SCHEMAS: list[str] = ["pg_catalog", "information_schema"]

    def __init__(self, connector: PostgresConnector) -> None:
        self._connector = connector
        self._postgis_installed: bool | None = None
        self._postgis_raster_installed: bool | None = None

    # ---------- introspection racine ----------

    def list_schemas(self) -> list[str]:
        """Retourne les schemas utilisateur ordonnes alphabetiquement.

        Note : psycopg3 ne fait pas l'expansion `IN %s` comme psycopg2.
        On utilise `<> ALL(%s)` avec un array PG (passe comme list Python).
        """
        query = """
            SELECT nspname
            FROM pg_catalog.pg_namespace
            WHERE nspname <> ALL(%s) AND nspname NOT LIKE 'pg\\_%%' ESCAPE '\\'
            ORDER BY nspname
        """
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(query, (self._SYSTEM_SCHEMAS,))
            return [row["nspname"] for row in cur.fetchall()]

    def check_extensions(self) -> dict[str, bool]:
        """Indique si PostGIS et postgis_raster sont installes dans la base."""
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT extname FROM pg_extension WHERE extname IN "
                "('postgis','postgis_raster','postgis_topology','postgis_sfcgal')"
            )
            installed = {row["extname"] for row in cur.fetchall()}
        self._postgis_installed = "postgis" in installed
        self._postgis_raster_installed = "postgis_raster" in installed
        return {
            "postgis": self._postgis_installed,
            "postgis_raster": self._postgis_raster_installed,
            "postgis_topology": "postgis_topology" in installed,
            "postgis_sfcgal": "postgis_sfcgal" in installed,
        }

    # ---------- listing des tables ----------

    def list_tables(self, schema: str) -> list[TableInfo]:
        """Liste les relations d'un schema, triees par taille totale decroissante.

        Utilise pg_class.reltuples pour une estimation RAPIDE du nombre de
        lignes, sans COUNT(*) sur la table. Les valeurs peuvent etre stales
        si ANALYZE n'a pas tourne recemment.
        """
        if self._postgis_installed is None:
            self.check_extensions()

        query = """
            WITH pk AS (
                SELECT n.nspname AS schema_name, c.relname AS table_name
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_index i ON i.indrelid = c.oid
                WHERE i.indisprimary AND n.nspname = %(schema)s
            ),
            geom AS (
                SELECT f_table_schema AS schema_name, f_table_name AS table_name
                FROM pg_catalog.pg_class g_c
                JOIN pg_catalog.pg_namespace g_n ON g_n.oid = g_c.relnamespace
                JOIN LATERAL (
                    SELECT 1 FROM information_schema.views
                    WHERE table_schema='public' AND table_name='geometry_columns'
                ) ON TRUE
                WHERE FALSE  -- placeholder, remplace ci-dessous si PostGIS present
            )
            SELECT
                n.nspname AS schema_name,
                c.relname AS table_name,
                c.relkind AS kind,
                c.reltuples::bigint AS estimated_rows,
                pg_total_relation_size(c.oid) AS total_size_bytes,
                pg_relation_size(c.oid) AS table_size_bytes,
                (SELECT COUNT(*)>0 FROM pk WHERE pk.schema_name=n.nspname AND pk.table_name=c.relname) AS has_pk,
                obj_description(c.oid, 'pg_class') AS comment
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %(schema)s
              AND c.relkind IN ('r','p','m')
            ORDER BY pg_total_relation_size(c.oid) DESC NULLS LAST, c.relname
        """

        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(query, {"schema": schema})
            rows = cur.fetchall()

            geom_tables: set[tuple[str, str]] = set()
            raster_tables: set[tuple[str, str]] = set()
            if self._postgis_installed:
                cur.execute(
                    "SELECT f_table_schema, f_table_name FROM public.geometry_columns "
                    "WHERE f_table_schema = %s",
                    (schema,),
                )
                geom_tables = {(r["f_table_schema"], r["f_table_name"]) for r in cur.fetchall()}
            if self._postgis_raster_installed:
                try:
                    cur.execute(
                        "SELECT r_table_schema, r_table_name FROM public.raster_columns "
                        "WHERE r_table_schema = %s",
                        (schema,),
                    )
                    raster_tables = {
                        (r["r_table_schema"], r["r_table_name"]) for r in cur.fetchall()
                    }
                except psycopg.errors.UndefinedTable:
                    pass

        return [
            TableInfo(
                schema=r["schema_name"],
                name=r["table_name"],
                kind=r["kind"],
                estimated_rows=int(r["estimated_rows"] or 0),
                total_size_bytes=r["total_size_bytes"],
                table_size_bytes=r["table_size_bytes"],
                has_primary_key=bool(r["has_pk"]),
                has_geometry=(r["schema_name"], r["table_name"]) in geom_tables,
                has_raster=(r["schema_name"], r["table_name"]) in raster_tables,
                comment=r["comment"],
            )
            for r in rows
        ]

    # ---------- details d'une table ----------

    def describe_table(self, schema: str, table: str) -> TableDetails:
        info = self._table_info(schema, table)
        columns = self._columns(schema, table)
        pk_cols = self._primary_key_columns(schema, table)
        fks = self._foreign_keys(schema, table)
        indexes = self._indexes(schema, table)
        geoms = self._geometry_columns(schema, table) if self._postgis_installed else []
        rasters = self._raster_columns(schema, table) if self._postgis_raster_installed else []

        # Enrichir les colonnes avec PK/FK/geometry metadata
        fk_columns: set[str] = set()
        for fk in fks:
            defn = fk.definition
            if "(" in defn:
                inside = defn[defn.find("(") + 1 : defn.find(")")]
                for col_name in [c.strip() for c in inside.split(",")]:
                    fk_columns.add(col_name)

        geom_map = {g.column: g for g in geoms}
        enriched: list[ColumnInfo] = []
        for col_info in columns:
            geom = geom_map.get(col_info.column.name)
            if geom:
                col = PgColumn(
                    name=col_info.column.name,
                    data_type=col_info.column.data_type,
                    udt_name=col_info.column.udt_name,
                    is_nullable=col_info.column.is_nullable,
                    character_maximum_length=col_info.column.character_maximum_length,
                    numeric_precision=col_info.column.numeric_precision,
                    numeric_scale=col_info.column.numeric_scale,
                    postgis_type=geom.type,
                    postgis_srid=geom.srid,
                )
            else:
                col = col_info.column
            enriched.append(
                ColumnInfo(
                    column=col,
                    default=col_info.default,
                    is_primary_key=col.name in pk_cols,
                    is_foreign_key=col.name in fk_columns,
                    comment=col_info.comment,
                )
            )

        return TableDetails(
            info=info,
            columns=enriched,
            indexes=indexes,
            foreign_keys=fks,
            primary_key_columns=pk_cols,
            geometry_columns=geoms,
            raster_columns=rasters,
        )

    def _table_info(self, schema: str, table: str) -> TableInfo:
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    n.nspname AS schema_name,
                    c.relname AS table_name,
                    c.relkind AS kind,
                    c.reltuples::bigint AS estimated_rows,
                    pg_total_relation_size(c.oid) AS total_size_bytes,
                    pg_relation_size(c.oid) AS table_size_bytes,
                    obj_description(c.oid, 'pg_class') AS comment
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s
                """,
                (schema, table),
            )
            row = cur.fetchone()
        if not row:
            raise LookupError(f"Table introuvable : {schema}.{table}")
        return TableInfo(
            schema=row["schema_name"],
            name=row["table_name"],
            kind=row["kind"],
            estimated_rows=int(row["estimated_rows"] or 0),
            total_size_bytes=row["total_size_bytes"],
            table_size_bytes=row["table_size_bytes"],
            has_primary_key=False,  # rempli par le caller si besoin
            has_geometry=False,
            has_raster=False,
            comment=row["comment"],
        )

    def _columns(self, schema: str, table: str) -> list[ColumnInfo]:
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    column_name,
                    data_type,
                    udt_name,
                    is_nullable,
                    character_maximum_length,
                    numeric_precision,
                    numeric_scale,
                    column_default,
                    ordinal_position,
                    col_description(
                        (quote_ident(table_schema)||'.'||quote_ident(table_name))::regclass,
                        ordinal_position
                    ) AS comment
                FROM information_schema.columns
                WHERE table_schema = %s AND table_name = %s
                ORDER BY ordinal_position
                """,
                (schema, table),
            )
            rows = cur.fetchall()
        return [
            ColumnInfo(
                column=PgColumn(
                    name=r["column_name"],
                    data_type=r["data_type"],
                    udt_name=r["udt_name"],
                    is_nullable=r["is_nullable"] == "YES",
                    character_maximum_length=r["character_maximum_length"],
                    numeric_precision=r["numeric_precision"],
                    numeric_scale=r["numeric_scale"],
                ),
                default=r["column_default"],
                is_primary_key=False,
                is_foreign_key=False,
                comment=r["comment"],
            )
            for r in rows
        ]

    def _primary_key_columns(self, schema: str, table: str) -> list[str]:
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.attname AS column_name
                FROM pg_index i
                JOIN pg_class c ON c.oid = i.indrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(i.indkey)
                WHERE i.indisprimary AND n.nspname = %s AND c.relname = %s
                ORDER BY array_position(i.indkey, a.attnum)
                """,
                (schema, table),
            )
            return [r["column_name"] for r in cur.fetchall()]

    def _foreign_keys(self, schema: str, table: str) -> list[ForeignKeyInfo]:
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT conname, pg_get_constraintdef(oid) AS defn
                FROM pg_constraint
                WHERE conrelid = (quote_ident(%s)||'.'||quote_ident(%s))::regclass
                  AND contype = 'f'
                ORDER BY conname
                """,
                (schema, table),
            )
            return [ForeignKeyInfo(name=r["conname"], definition=r["defn"]) for r in cur.fetchall()]

    def _indexes(self, schema: str, table: str) -> list[IndexInfo]:
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    i.relname AS index_name,
                    pg_get_indexdef(ix.indexrelid) AS definition,
                    ix.indisprimary AS is_primary,
                    ix.indisunique AS is_unique
                FROM pg_class t
                JOIN pg_namespace n ON n.oid = t.relnamespace
                JOIN pg_index ix ON ix.indrelid = t.oid
                JOIN pg_class i ON i.oid = ix.indexrelid
                WHERE n.nspname = %s AND t.relname = %s
                ORDER BY i.relname
                """,
                (schema, table),
            )
            return [
                IndexInfo(
                    name=r["index_name"],
                    definition=r["definition"],
                    is_primary=r["is_primary"],
                    is_unique=r["is_unique"],
                )
                for r in cur.fetchall()
            ]

    def _geometry_columns(self, schema: str, table: str) -> list[GeometryColumn]:
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    f_table_schema, f_table_name, f_geometry_column,
                    srid, type, coord_dimension
                FROM public.geometry_columns
                WHERE f_table_schema = %s AND f_table_name = %s
                """,
                (schema, table),
            )
            return [
                GeometryColumn(
                    schema=r["f_table_schema"],
                    table=r["f_table_name"],
                    column=r["f_geometry_column"],
                    type=r["type"],
                    srid=r["srid"],
                    dimension=r["coord_dimension"],
                )
                for r in cur.fetchall()
            ]

    def _raster_columns(self, schema: str, table: str) -> list[RasterColumn]:
        with self._connector.connect() as conn, conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    SELECT
                        r_table_schema, r_table_name, r_raster_column,
                        srid, num_bands, pixel_types, out_db
                    FROM public.raster_columns
                    WHERE r_table_schema = %s AND r_table_name = %s
                    """,
                    (schema, table),
                )
                rows = cur.fetchall()
            except psycopg.errors.UndefinedTable:
                return []
        return [
            RasterColumn(
                schema=r["r_table_schema"],
                table=r["r_table_name"],
                column=r["r_raster_column"],
                srid=r["srid"],
                num_bands=r["num_bands"],
                pixel_types=list(r["pixel_types"] or []),
                out_db=any(r["out_db"]) if r["out_db"] else False,
            )
            for r in rows
        ]

    # ---------- echantillon de donnees ----------

    def sample_rows(
        self, schema: str, table: str, limit: int = 10, geom_as_text: bool = True
    ) -> list[dict[str, Any]]:
        """Retourne un petit echantillon de lignes, en texte pour les geometries."""
        geom_cols: list[str] = []
        if self._postgis_installed:
            for gc in self._geometry_columns(schema, table):
                geom_cols.append(gc.column)

        with self._connector.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
            # On selectionne les colonnes en transformant les geometries en texte
            # pour eviter de ramener d'enormes binaires.
            cur.execute(
                sql.SQL(
                    "SELECT column_name, udt_name FROM information_schema.columns "
                    "WHERE table_schema = %s AND table_name = %s "
                    "ORDER BY ordinal_position"
                ),
                (schema, table),
            )
            col_rows = cur.fetchall()

            select_parts: list[sql.Composable] = []
            for cr in col_rows:
                name = cr["column_name"]
                if name in geom_cols and geom_as_text:
                    select_parts.append(
                        sql.SQL("ST_AsEWKT({}) AS {}").format(
                            sql.Identifier(name), sql.Identifier(name)
                        )
                    )
                elif cr["udt_name"] == "raster":
                    # Ne pas ramener le binaire raster, juste un apercu
                    select_parts.append(
                        sql.SQL("ST_Summary({})::text AS {}").format(
                            sql.Identifier(name), sql.Identifier(name)
                        )
                    )
                else:
                    select_parts.append(sql.Identifier(name))

            query = sql.SQL("SELECT {cols} FROM {schema}.{table} LIMIT %s").format(
                cols=sql.SQL(", ").join(select_parts),
                schema=sql.Identifier(schema),
                table=sql.Identifier(table),
            )
            cur.execute(query, (limit,))
            return list(cur.fetchall())
