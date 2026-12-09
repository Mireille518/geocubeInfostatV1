"""Tests du fix import de fichiers (create auto, infra vs data, statuts)."""
from __future__ import annotations

import pandas as pd
import pytest

from core.loader import ClickHouseLoader, _sanitize_column, infer_ch_schema
from metadata.sync_state import RunStatus


# ---------- infer_ch_schema ----------

def test_infer_schema_int_float_string():
    df = pd.DataFrame({"a": [1, 2, 3], "b": [1.5, 2.5, 3.5], "c": ["x", "y", "z"]})
    schema = infer_ch_schema(df)
    schema_dict = dict(schema)
    assert schema_dict["a"] == "Nullable(Int64)"
    assert schema_dict["b"] == "Nullable(Float64)"
    assert schema_dict["c"] == "Nullable(String)"


def test_infer_schema_datetime():
    df = pd.DataFrame({"when": pd.to_datetime(["2024-01-01", "2024-01-02"])})
    schema = dict(infer_ch_schema(df))
    assert "DateTime64" in schema["when"]


def test_infer_schema_bool():
    df = pd.DataFrame({"flag": [True, False, True]})
    schema = dict(infer_ch_schema(df))
    assert schema["flag"] == "Nullable(Bool)"


def test_infer_schema_sanitizes_column_names():
    """Les colonnes avec espaces / accents sont nettoyees pour CH."""
    df = pd.DataFrame({"Nom Prenom": [1], "email@": [2], "  foo bar  ": [3]})
    schema = infer_ch_schema(df)
    names = [c[0] for c in schema]
    assert "Nom_Prenom" in names
    assert "email" in names
    assert "foo_bar" in names


def test_infer_schema_handles_unicode():
    df = pd.DataFrame({"Catégorie": ["a"], "Prénom": ["b"]})
    names = [c[0] for c in infer_ch_schema(df)]
    assert "Categorie" in names
    assert "Prenom" in names


def test_infer_schema_handles_numeric_prefix():
    df = pd.DataFrame({"1er_trimestre": [1]})
    names = [c[0] for c in infer_ch_schema(df)]
    assert names[0].startswith("_")


def test_sanitize_column_empty_fallback():
    assert _sanitize_column("___") == "col"


# ---------- classify_insert_error (depuis ui.import_files) ----------

def test_classify_unknown_table_is_infra():
    from ui.import_files import _classify_insert_error
    exc = RuntimeError(
        "Code: 60. DB::Exception: Table geocube.X does not exist. (UNKNOWN_TABLE)"
    )
    assert _classify_insert_error(exc) == "infra"


def test_classify_connection_refused_is_infra():
    from ui.import_files import _classify_insert_error
    assert _classify_insert_error(ConnectionError("Connection refused")) == "infra"


def test_classify_auth_failed_is_infra():
    from ui.import_files import _classify_insert_error
    assert _classify_insert_error(RuntimeError("Code: 516. Authentication failed")) == "infra"


def test_classify_type_mismatch_is_data():
    from ui.import_files import _classify_insert_error
    assert _classify_insert_error(
        ValueError("Expected Int32 got String for column id"),
    ) == "data"


# ---------- create_table_from_dataframe (via dryrun) ----------

def test_create_table_from_dataframe_dryrun_runs_without_crash():
    """Avec le client dryrun, le DDL est juste journalise."""
    from core.clickhouse_connector import DryRunClient
    from config.settings import ClickHouseSettings, ClickHouseMode
    cfg = ClickHouseSettings(mode=ClickHouseMode.dryrun)
    cli = DryRunClient(cfg)
    loader = ClickHouseLoader(cli)
    df = pd.DataFrame({"id": [1, 2], "nom": ["a", "b"]})
    ch_cols = loader.create_table_from_dataframe("mydb", "mytable", df)
    assert ch_cols[0][0] == "id"
    assert "Int64" in ch_cols[0][1]


def test_create_table_from_dataframe_uses_order_by_when_valid():
    """Le DDL utilise la colonne order_by si elle existe dans le df."""
    from unittest.mock import MagicMock
    loader = ClickHouseLoader(MagicMock())
    df = pd.DataFrame({"id": [1, 2], "x": [0.1, 0.2]})
    # On patche _exec pour recuperer la requete DDL emise
    ddl_captured: list[str] = []
    loader._exec = lambda q: ddl_captured.append(q)  # type: ignore
    loader.create_table_from_dataframe("db", "t", df, order_by="id")
    assert "ORDER BY `id`" in ddl_captured[0]


def test_create_table_from_dataframe_fallback_tuple():
    """Si order_by absent du df, ORDER BY tuple()."""
    from unittest.mock import MagicMock
    loader = ClickHouseLoader(MagicMock())
    df = pd.DataFrame({"a": [1]})
    ddl: list[str] = []
    loader._exec = lambda q: ddl.append(q)  # type: ignore
    loader.create_table_from_dataframe("db", "t", df, order_by="colonne_inexistante")
    assert "ORDER BY tuple()" in ddl[0]


# ---------- RunStatus enum ----------

def test_run_status_has_completed_with_errors():
    assert RunStatus.completed_with_errors.value == "completed_with_errors"


def test_run_status_has_completed():
    assert RunStatus.completed.value == "completed"


def test_run_status_ok_still_present_for_legacy():
    """Les anciens imports avec status='ok' doivent rester lisibles."""
    assert RunStatus.ok.value == "ok"
