"""Tests du helper sanitize_ch_identifier (loader.py).

Valide que les noms de schemas PG sont correctement transformes en
identifiants ClickHouse valides (bases, tables, colonnes).
"""
from __future__ import annotations

import pytest

from core.loader import sanitize_ch_identifier


class TestSanitizeChIdentifier:
    def test_simple_schema_name_unchanged(self) -> None:
        assert sanitize_ch_identifier("paca") == "paca"

    def test_mixed_case_preserved(self) -> None:
        # ClickHouse accepte les identifiants case-sensitive avec backticks :
        # on ne force pas en minuscules, on preserve.
        assert sanitize_ch_identifier("PACA") == "PACA"
        assert sanitize_ch_identifier("MyData") == "MyData"

    def test_accents_stripped_via_nfkd(self) -> None:
        assert sanitize_ch_identifier("donnees_regionales") == "donnees_regionales"
        assert sanitize_ch_identifier("cafe") == "cafe"
        assert sanitize_ch_identifier("regions") == "regions"

    def test_spaces_replaced_by_underscore(self) -> None:
        assert sanitize_ch_identifier("mon schema") == "mon_schema"
        assert sanitize_ch_identifier("data  source") == "data_source"

    def test_special_chars_replaced(self) -> None:
        assert sanitize_ch_identifier("schema-test") == "schema_test"
        assert sanitize_ch_identifier("my.schema") == "my_schema"
        assert sanitize_ch_identifier("schema@prod") == "schema_prod"

    def test_leading_digit_gets_underscore_prefix(self) -> None:
        assert sanitize_ch_identifier("2024_data") == "_2024_data"
        assert sanitize_ch_identifier("1st_quarter") == "_1st_quarter"

    def test_empty_falls_back(self) -> None:
        assert sanitize_ch_identifier("") == "db"
        assert sanitize_ch_identifier("", fallback="geocube") == "geocube"

    def test_only_special_chars_falls_back(self) -> None:
        assert sanitize_ch_identifier("---", fallback="x") == "x"
        assert sanitize_ch_identifier("@@@", fallback="y") == "y"

    def test_none_not_allowed_falls_back(self) -> None:
        # Resilient : si l'appelant passe None par erreur, on ne crash pas.
        assert sanitize_ch_identifier(None, fallback="z") == "z"  # type: ignore[arg-type]

    def test_multiple_underscores_collapsed(self) -> None:
        assert sanitize_ch_identifier("a___b") == "a_b"
        assert sanitize_ch_identifier("a.-.b") == "a_b"

    def test_trailing_underscores_stripped(self) -> None:
        assert sanitize_ch_identifier("paca_") == "paca"
        assert sanitize_ch_identifier("_paca_") == "paca"

    def test_real_world_pg_schemas(self) -> None:
        # Cas issus du vrai GeoCube : schemas usuels PG.
        cases = {
            "paca": "paca",
            "public": "public",
            "autre_schema": "autre_schema",
            "schema-dev": "schema_dev",
            "V2 data": "V2_data",
            "2024": "_2024",
            "info_stat": "info_stat",
        }
        for pg_schema, expected in cases.items():
            assert sanitize_ch_identifier(pg_schema) == expected, (
                f"Mapping PG '{pg_schema}' devrait donner '{expected}'"
            )


class TestIntegrationWithLoaderInternals:
    """Verifie que l'ancien helper prive garde son comportement."""

    def test_private_helper_still_available(self) -> None:
        # _sanitize_column reste utilise en interne par infer_ch_schema :
        # il doit continuer a renvoyer "col" pour un nom vide.
        from core.loader import _sanitize_column

        assert _sanitize_column("") == "col"
        assert _sanitize_column("Nom Prenom") == "Nom_Prenom"

    def test_fallback_differs_between_use_cases(self) -> None:
        # Une colonne vide -> "col" ; une base vide -> "db".
        from core.loader import _sanitize_column

        assert _sanitize_column("") == "col"
        assert sanitize_ch_identifier("") == "db"


@pytest.mark.parametrize(
    "pg_schema,expected_ch_db",
    [
        ("paca", "paca"),
        ("autre_schema", "autre_schema"),
        ("public", "public"),
    ],
)
def test_default_ch_database_matches_pg_schema(
    pg_schema: str, expected_ch_db: str,
) -> None:
    """Contrat : pour les schemas PG valides courants, la base CH proposee
    doit etre IDENTIQUE au nom du schema (pas de transformation).
    """
    assert sanitize_ch_identifier(pg_schema) == expected_ch_db
