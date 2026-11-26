"""Transformation des lignes PostgreSQL vers un format accepte par ClickHouse.

Pour le POC Phase 4, on reste sur des tables relationnelles plates :
- scalaires (int, float, text, date, timestamp, bool, uuid, numeric)
- JSON / JSONB -> serialises en String
- bytea -> hex String (si jamais une colonne apparait)
- geometrie / raster : HORS SCOPE Phase 4. Si detecte, on leve
  TransformationNotSupported pour forcer l'operateur a choisir une
  autre table.

Sortie : list[list[Any]] (rows) + list[str] (columns), le format attendu
par clickhouse-connect `insert(table, data=rows, column_names=columns)`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import Any
from uuid import UUID

from config.logging import get_logger

logger = get_logger(__name__)


class TransformationNotSupported(Exception):
    """Levee lorsqu'un type rencontre n'est pas gere en Phase 4."""


@dataclass
class TransformResult:
    rows: list[list[Any]]
    columns: list[str]
    skipped_columns: list[str]   # pour info UI, non vide = geometries/rasters ignores


_UNSUPPORTED_POC_TYPES = ("geometry", "geography", "raster")


def _convert_scalar(value: Any) -> Any:
    """Convertit un scalaire Python issu de psycopg vers un type sur
    du cote ClickHouse (clickhouse-connect sait gerer la plupart)."""
    if value is None:
        return None
    if isinstance(value, (bool, int, float, str, bytes)):
        return value
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (datetime, date, time)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (IPv4Address, IPv6Address, IPv4Network, IPv6Network)):
        return str(value)
    if isinstance(value, memoryview):
        return bytes(value)
    if isinstance(value, (list, tuple)):
        return [_convert_scalar(v) for v in value]
    if isinstance(value, dict):
        import json
        return json.dumps(value, ensure_ascii=False, default=str)
    # Fallback : stringifier pour ne pas faire tomber l'insertion.
    return str(value)


def transform_rows(
    rows: list[dict],
    columns: list[str],
    skip_columns: list[str] | None = None,
) -> TransformResult:
    """Transforme un lot (list[dict]) en (list[list], list[str]).

    skip_columns : colonnes a ne pas transferer (ex. geometries en Phase 4).
    """
    skip_set = set(skip_columns or [])
    kept = [c for c in columns if c not in skip_set]

    out_rows: list[list[Any]] = []
    for row in rows:
        out_rows.append([_convert_scalar(row.get(c)) for c in kept])

    return TransformResult(rows=out_rows, columns=kept, skipped_columns=list(skip_set))


def detect_unsupported_columns(pg_columns: list[dict]) -> list[str]:
    """Retourne les noms de colonnes non gerees par le POC Phase 4.

    Chaque entree : {name, udt_name, data_type}.
    """
    out: list[str] = []
    for c in pg_columns:
        udt = (c.get("udt_name") or "").lower()
        if udt in _UNSUPPORTED_POC_TYPES:
            out.append(c["name"])
    return out
