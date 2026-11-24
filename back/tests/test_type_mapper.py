"""Tests du module type_mapper (pur, sans E/S)."""
from __future__ import annotations

import pytest

from core.type_mapper import PgColumn, generate_create_table_ddl, map_column


def _col(udt: str, data_type: str | None = None, nullable: bool = False, **kw) -> PgColumn:
    return PgColumn(
        name=kw.pop("name", "c"),
        data_type=data_type or udt,
        udt_name=udt,
        is_nullable=nullable,
        **kw,
    )


@pytest.mark.parametrize(
    "udt,expected",
    [
        ("int2", "Int16"),
        ("int4", "Int32"),
        ("int8", "Int64"),
        ("float4", "Float32"),
        ("float8", "Float64"),
        ("bool", "Bool"),
        ("uuid", "UUID"),
        ("date", "Date32"),
        ("timestamp", "DateTime64(6)"),
        ("timestamptz", "DateTime64(6, 'UTC')"),
        ("text", "String"),
        ("varchar", "String"),
    ],
)
def test_scalar_mapping_not_null(udt, expected):
    m = map_column(_col(udt))
    assert m.ch_type == expected
    assert not m.needs_review


def test_nullable_wraps_type():
    m = map_column(_col("int4", nullable=True))
    assert m.ch_type == "Nullable(Int32)"


def test_numeric_with_precision():
    m = map_column(_col("numeric", numeric_precision=10, numeric_scale=2))
    assert m.ch_type == "Decimal(10, 2)"
    assert not m.needs_review


def test_numeric_without_precision_flags_review():
    m = map_column(_col("numeric"))
    assert m.ch_type == "Decimal(38, 10)"
    assert m.needs_review
    assert any("fallback" in n for n in m.notes)


def test_geometry_notes_srid():
    m = map_column(_col("geometry", postgis_type="POLYGON", postgis_srid=4326))
    assert m.ch_type == "String"
    assert any("WKB" in n for n in m.notes)
    assert any("4326" in n for n in m.notes)


def test_raster_flagged_for_review():
    m = map_column(_col("raster"))
    assert m.needs_review
    assert any("GeoTIFF" in n for n in m.notes)


def test_array_nullable_moves_inside():
    m = map_column(_col("_int4", data_type="ARRAY", nullable=True))
    assert m.ch_type == "Array(Nullable(Int32))"


def test_array_not_null_no_double_wrap():
    m = map_column(_col("_text", data_type="ARRAY", nullable=False))
    assert m.ch_type == "Array(String)"


def test_unknown_type_flagged():
    m = map_column(_col("some_enum_type"))
    assert m.needs_review
    assert m.ch_type == "String"


def test_json_not_flagged_but_noted():
    m = map_column(_col("jsonb"))
    assert m.ch_type == "String"
    assert not m.needs_review
    assert any("JSON" in n for n in m.notes)


def test_ddl_generation_with_pk():
    cols = [
        map_column(_col("int8", name="id")),
        map_column(_col("text", name="label", nullable=True)),
    ]
    ddl = generate_create_table_ddl(
        database="geocube",
        table_name="exemple",
        mappings=cols,
        primary_key_columns=["id"],
    )
    assert "CREATE TABLE IF NOT EXISTS `geocube`.`exemple`" in ddl
    assert "`id` Int64" in ddl
    assert "`label` Nullable(String)" in ddl
    assert "PRIMARY KEY (`id`)" in ddl
    assert "ORDER BY (`id`)" in ddl


def test_ddl_without_pk_has_todo():
    cols = [map_column(_col("int4", name="x"))]
    ddl = generate_create_table_ddl(
        database="db", table_name="t", mappings=cols, primary_key_columns=[]
    )
    assert "TODO" in ddl
    assert "ORDER BY tuple()" in ddl


def test_ddl_adds_srid_column_for_geometries():
    geom_col = PgColumn(
        name="geom",
        data_type="USER-DEFINED",
        udt_name="geometry",
        is_nullable=False,
        postgis_type="POLYGON",
        postgis_srid=2154,
    )
    cols = [
        map_column(_col("int8", name="id")),
        map_column(geom_col),
    ]
    ddl = generate_create_table_ddl(
        database="db",
        table_name="zones",
        mappings=cols,
        primary_key_columns=["id"],
        include_srid_columns={"geom": 2154},
    )
    assert "`geom` String" in ddl
    assert "`geom__srid` Int32 DEFAULT 2154" in ddl
