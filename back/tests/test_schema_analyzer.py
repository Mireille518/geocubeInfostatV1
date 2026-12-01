"""Tests de non-regression sur SchemaAnalyzer.

Le point sensible est `list_schemas()` : la requete utilise
`<> ALL(%s)` et passe une LISTE Python au driver psycopg 3.

Un tuple serait adapte en record composite (ROW(...)) et PostgreSQL
leverait une erreur de syntaxe pres de « $1 ». Ces tests empechent
ce bug de revenir, sans avoir besoin d'une vraie base PG.
"""
from __future__ import annotations

import inspect
import re

from core.schema_analyzer import SchemaAnalyzer


def _query_body(method) -> str:
    """Isole le corps SQL d'une methode : on prend uniquement les
    morceaux entre guillemets triples pour eviter de matcher la
    docstring Python ou les commentaires.
    """
    src = inspect.getsource(method)
    # Capture le contenu de la 1ere triple-string trouvee apres le = """
    # Format : query = \"\"\"...\"\"\"
    m = re.search(r'query\s*=\s*"""(.*?)"""', src, re.DOTALL)
    return m.group(1) if m else ""


def test_system_schemas_is_a_list_not_a_tuple():
    """La variable doit etre une list : psycopg3 l'adapte alors en text[].

    Un tuple est pris par psycopg3 pour un record composite, ce qui
    rend `nspname <> ALL(%s)` incompatible avec le parametre.
    """
    assert isinstance(SchemaAnalyzer._SYSTEM_SCHEMAS, list), (
        "_SYSTEM_SCHEMAS doit etre une liste (compatibilite psycopg3 "
        "pour <> ALL(%s))."
    )
    # Garde-fou : conserver les exclusions historiques.
    assert "pg_catalog" in SchemaAnalyzer._SYSTEM_SCHEMAS
    assert "information_schema" in SchemaAnalyzer._SYSTEM_SCHEMAS


def test_list_schemas_query_uses_all_not_bare_in():
    """La requete SQL embarquee doit utiliser ALL(%s), pas `IN %s`."""
    body = _query_body(SchemaAnalyzer.list_schemas)
    assert body, "Impossible de localiser la requete dans list_schemas"
    # Bug d'origine : IN %s dans le body SQL (hors docstring)
    assert "IN %s" not in body, (
        "Regression : IN %s est de retour dans la requete. "
        "psycopg3 ne fait pas l'expansion comme psycopg2, utiliser "
        "<> ALL(%s) avec une liste."
    )
    assert "ALL(%s)" in body, (
        "La requete list_schemas doit utiliser ALL(%s) pour exclure "
        "les schemas systeme."
    )


def test_list_schemas_still_excludes_pg_prefixed():
    """Les schemas commencant par pg_ (hors pg_catalog) doivent rester exclus."""
    body = _query_body(SchemaAnalyzer.list_schemas)
    assert "NOT LIKE" in body and "pg" in body, (
        "L'exclusion des schemas internes pg_* doit rester en place."
    )


def test_list_tables_has_no_join_lateral_without_alias():
    """La requete list_tables ne doit pas contenir un `JOIN LATERAL (...)` sans alias.

    Historiquement, une CTE `geom` embarquait un `JOIN LATERAL (...) ON TRUE`
    sans alias, declenchant l'erreur PG :
      la sous-requete du FROM doit avoir un alias
    La CTE etait de plus du code mort (WHERE FALSE, jamais SELECTED), les
    informations geometrie sont fournies par geometry_columns en aval.
    """
    body = _query_body(SchemaAnalyzer.list_tables)
    assert body, "Impossible de localiser la requete dans list_tables"
    assert "JOIN LATERAL" not in body, (
        "Regression : JOIN LATERAL reintroduit dans list_tables. "
        "Si une sous-requete est necessaire, lui donner un alias explicite "
        "(ex. ') sub ON TRUE')."
    )
    # Garde-fou : la CTE `pk` (utile) doit rester
    assert "WITH pk AS" in body


def test_list_tables_keeps_core_columns():
    """La SELECT finale doit continuer a exposer les colonnes utilisees par TableInfo."""
    body = _query_body(SchemaAnalyzer.list_tables)
    for col in (
        "schema_name",
        "table_name",
        "kind",
        "estimated_rows",
        "total_size_bytes",
        "table_size_bytes",
        "has_pk",
        "comment",
    ):
        assert col in body, f"Colonne manquante dans list_tables : {col}"
