"""Correspondance entre les types PostgreSQL/PostGIS et ClickHouse.

Ce module est **pur** : aucune E/S, aucune dependance a psycopg. Il prend
en entree une description de colonne PG et renvoie un plan de mapping
vers un type ClickHouse, accompagne de notes et d'un drapeau indiquant
si une revue humaine est necessaire.

Regles essentielles :
- Toute colonne NULLable PG devient Nullable(T) en ClickHouse,
  SAUF pour les types Array (ClickHouse interdit Nullable(Array), on
  deplace la nullabilite a l'interieur : Array(Nullable(T))).
- Les geometries PostGIS sont stockees en String (WKB hex) par defaut :
  preserve les coordonnees et le SRID (stocke dans une colonne separee).
- Les rasters ne sont pas migres en ClickHouse. Une table de metadonnees
  separee referencera les fichiers GeoTIFF exportes (strategie validee P1).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class PgColumn:
    """Description minimale d'une colonne PostgreSQL."""
    name: str
    data_type: str                            # information_schema.data_type (ex: 'integer', 'ARRAY')
    udt_name: str                             # information_schema.udt_name (ex: 'int4', 'geometry', '_int4')
    is_nullable: bool
    character_maximum_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    # Metadonnees PostGIS resolues en dehors d'information_schema
    postgis_type: str | None = None           # 'POINT', 'POLYGON', 'MULTIPOLYGON', ...
    postgis_srid: int | None = None


@dataclass(frozen=True)
class ChTypeMapping:
    """Resultat du mapping vers un type ClickHouse."""
    column: str
    pg_type: str                              # libelle humain (ex: 'numeric(10,2)', 'geometry(POLYGON,4326)')
    ch_type: str                              # expression ClickHouse (ex: 'Nullable(Decimal(10,2))')
    needs_review: bool = False
    notes: list[str] = field(default_factory=list)


_INT_UDT = {"int2": "Int16", "int4": "Int32", "int8": "Int64", "serial": "Int32", "bigserial": "Int64"}
_FLOAT_UDT = {"float4": "Float32", "float8": "Float64"}
_STRING_UDT = {
    "text", "varchar", "bpchar", "char", "name", "citext",
    "cidr", "inet", "macaddr", "macaddr8", "xml", "tsvector", "tsquery",
    "ltree", "bit", "varbit",
}
_DATETIME_WITH_TZ = {"timestamptz", "timetz"}


def _wrap_nullable(ch_type: str, is_nullable: bool, is_array: bool) -> str:
    """Enveloppe dans Nullable(...) sauf pour les Array (regle ClickHouse)."""
    if not is_nullable:
        return ch_type
    if is_array:
        return ch_type
    return f"Nullable({ch_type})"


def _format_pg_type(col: PgColumn) -> str:
    """Produit un libelle lisible du type PG, utile pour l'affichage."""
    if col.postgis_type:
        if col.postgis_srid:
            return f"{col.udt_name}({col.postgis_type}, SRID {col.postgis_srid})"
        return f"{col.udt_name}({col.postgis_type})"
    if col.udt_name in ("numeric", "decimal") and col.numeric_precision:
        if col.numeric_scale is not None:
            return f"numeric({col.numeric_precision},{col.numeric_scale})"
        return f"numeric({col.numeric_precision})"
    if col.udt_name in ("varchar", "bpchar", "char") and col.character_maximum_length:
        return f"{col.udt_name}({col.character_maximum_length})"
    if col.data_type == "ARRAY" and col.udt_name.startswith("_"):
        return f"{col.udt_name[1:]}[]"
    return col.udt_name


def _map_scalar(udt: str, col: PgColumn) -> tuple[str, list[str], bool]:
    """Mappe un type scalaire. Retourne (ch_type, notes, needs_review)."""
    notes: list[str] = []

    if udt in _INT_UDT:
        return _INT_UDT[udt], notes, False

    if udt in _FLOAT_UDT:
        return _FLOAT_UDT[udt], notes, False

    if udt in ("numeric", "decimal"):
        p = col.numeric_precision
        s = col.numeric_scale
        if p is not None and s is not None and 1 <= p <= 76 and 0 <= s <= p:
            return f"Decimal({p}, {s})", notes, False
        notes.append(
            "numeric sans precision/echelle: fallback Decimal(38, 10). A valider manuellement."
        )
        return "Decimal(38, 10)", notes, True

    if udt == "bool":
        return "Bool", notes, False

    if udt == "uuid":
        return "UUID", notes, False

    if udt in _STRING_UDT:
        return "String", notes, False

    if udt == "bytea":
        notes.append("bytea -> String : encoder en hex lors de l'extraction (ou base64).")
        return "String", notes, False

    if udt == "date":
        return "Date32", notes, False

    if udt in ("timestamp",):
        return "DateTime64(6)", notes, False

    if udt == "timestamptz":
        return "DateTime64(6, 'UTC')", notes, False

    if udt == "time":
        notes.append("time -> String : ClickHouse n'a pas de type temps seul.")
        return "String", notes, True

    if udt == "timetz":
        notes.append("timetz -> String : convertir le fuseau cote extraction.")
        return "String", notes, True

    if udt == "interval":
        notes.append("interval -> String : ClickHouse n'a pas de type intervalle.")
        return "String", notes, True

    if udt in ("json", "jsonb"):
        notes.append(
            "json/jsonb -> String (JSON brut). Utiliser JSONExtract* en requete. "
            "Un passage au type experimental JSON peut etre envisage plus tard."
        )
        return "String", notes, False

    if udt == "money":
        notes.append("money -> Decimal(19, 4). Verifier la devise et les arrondis.")
        return "Decimal(19, 4)", notes, True

    if udt == "geometry":
        parts = ["Stockage WKB hex (ST_AsBinary)."]
        if col.postgis_srid:
            parts.append(f"SRID source: {col.postgis_srid} (a conserver dans une colonne separee).")
        notes.extend(parts)
        return "String", notes, False

    if udt == "geography":
        notes.append(
            "geography -> String (WKB hex). Pas d'index spatial natif ClickHouse."
        )
        return "String", notes, False

    if udt == "raster":
        notes.append(
            "raster: NE PAS migrer en ClickHouse. "
            "Strategie : export GeoTIFF + table de metadonnees (chemin, SRID, bbox, hash)."
        )
        return "String", notes, True

    # Type inconnu / defini par l'utilisateur (enum, composite, etc.)
    notes.append(f"Type non standard '{udt}' -> String. Revue manuelle recommandee.")
    return "String", notes, True


def map_column(col: PgColumn) -> ChTypeMapping:
    """Fonction principale : retourne le plan de mapping pour une colonne."""
    is_array = col.data_type == "ARRAY"

    if is_array:
        inner_udt = col.udt_name.lstrip("_")
        inner_col = PgColumn(
            name=col.name,
            data_type=inner_udt,
            udt_name=inner_udt,
            is_nullable=col.is_nullable,
            numeric_precision=col.numeric_precision,
            numeric_scale=col.numeric_scale,
            character_maximum_length=col.character_maximum_length,
        )
        inner_ch, inner_notes, needs_review = _map_scalar(inner_udt, inner_col)
        # Nullabilite : elements du tableau nullable, pas le tableau lui-meme.
        inner_wrapped = f"Nullable({inner_ch})" if col.is_nullable else inner_ch
        ch_type = f"Array({inner_wrapped})"
        return ChTypeMapping(
            column=col.name,
            pg_type=_format_pg_type(col),
            ch_type=ch_type,
            needs_review=needs_review,
            notes=inner_notes,
        )

    ch_type, notes, needs_review = _map_scalar(col.udt_name, col)
    return ChTypeMapping(
        column=col.name,
        pg_type=_format_pg_type(col),
        ch_type=_wrap_nullable(ch_type, col.is_nullable, is_array=False),
        needs_review=needs_review,
        notes=notes,
    )


def generate_create_table_ddl(
    database: str,
    table_name: str,
    mappings: list[ChTypeMapping],
    primary_key_columns: list[str],
    *,
    include_srid_columns: dict[str, int] | None = None,
) -> str:
    """Genere un DDL CREATE TABLE ClickHouse propose.

    Note : c'est une proposition a revoir manuellement avant execution.
    L'engine, l'ORDER BY et le PARTITION BY dependent de la structure
    reelle des donnees et du modele de requete.
    """
    include_srid_columns = include_srid_columns or {}
    cols_sql: list[str] = []

    for m in mappings:
        cols_sql.append(f"    `{m.column}` {m.ch_type}")
        # Ajouter une colonne de SRID a cote de chaque geometrie
        if m.column in include_srid_columns:
            srid = include_srid_columns[m.column]
            cols_sql.append(f"    `{m.column}__srid` Int32 DEFAULT {srid}")

    if primary_key_columns:
        pk = ", ".join(f"`{c}`" for c in primary_key_columns)
        order_by = f"ORDER BY ({pk})"
        primary_sql = f"\nPRIMARY KEY ({pk})"
    else:
        first_col = mappings[0].column if mappings else "tuple()"
        order_by = f"ORDER BY tuple()  -- TODO: pas de PK detectee, choisir une cle de tri ({first_col}?)"
        primary_sql = ""

    return (
        f"-- DDL propose a valider manuellement avant CREATE TABLE.\n"
        f"CREATE TABLE IF NOT EXISTS `{database}`.`{table_name}`\n"
        f"(\n"
        + ",\n".join(cols_sql)
        + "\n)\n"
        + "ENGINE = MergeTree()"
        + primary_sql
        + f"\n{order_by}\n"
        + "SETTINGS index_granularity = 8192;"
    )
