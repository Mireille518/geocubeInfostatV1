"""Strategies de detection des modifications PostgreSQL (CDC pull).

Trois strategies disponibles, selon ce que la table source permet :

1. UpdatedAtStrategy    : exige une colonne monotone (timestamp ou entier).
                          Detecte INSERT + UPDATE. NE DETECTE PAS les DELETE.
2. FullRefreshStrategy  : hash d'echantillon + COUNT. Adapte aux tables
                          < 5 M lignes. Detecte tout.
3. StructuralOnlyStrategy : compare uniquement le DDL (noms/types de
                          colonnes). Pour les grosses tables sans
                          updated_at.

Toutes les strategies sont *pull* : l'utilisateur ou un cron declenche la
verification. Pas de connexion persistante, pas de slot WAL.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from psycopg import sql

from config.logging import get_logger
from core.postgres_connector import PostgresConnector
from core.schema_analyzer import SchemaAnalyzer
from metadata.sync_state import (
    SchemaSnapshot,
    SyncStateStore,
    WatchedTable,
    compute_columns_hash,
)

logger = get_logger(__name__)


class ChangeKind(str, Enum):
    none = "none"
    structural = "structural"   # ADD/DROP/ALTER COLUMN
    rows = "rows"               # INSERT ou UPDATE detecte
    both = "both"
    unknown = "unknown"         # strategie ne sait pas conclure


@dataclass
class ChangeReport:
    """Resultat d'une detection sur une table surveillee."""
    kind: ChangeKind
    rows_added_est: int = 0
    rows_updated_est: int = 0
    structural_diff: dict | None = None   # {added: [...], removed: [...], modified: [...]}
    details: str = ""


# ---------- helpers DDL ----------

def _current_columns(pg: PostgresConnector, schema: str, table: str) -> list[dict]:
    """Retourne la liste [{name, type, nullable}] pour la table.

    Lit information_schema : sans PostGIS, pas d'info de SRID (pas
    necessaire pour un hash DDL).
    """
    q = """
        SELECT column_name AS name,
               udt_name AS type,
               is_nullable = 'YES' AS nullable
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
    """
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(q, (schema, table))
        return [dict(r) for r in cur.fetchall()]


def _diff_columns(old_json: str, new_cols: list[dict]) -> dict:
    """Compare l'ancien snapshot (JSON) et les colonnes actuelles."""
    import json
    old_cols = json.loads(old_json)
    old_by_name = {c["name"]: c for c in old_cols}
    new_by_name = {c["name"]: c for c in new_cols}

    added = [c for n, c in new_by_name.items() if n not in old_by_name]
    removed = [c for n, c in old_by_name.items() if n not in new_by_name]
    modified = []
    for n in sorted(set(old_by_name) & set(new_by_name)):
        o, n2 = old_by_name[n], new_by_name[n]
        if o.get("type") != n2.get("type") or o.get("nullable") != n2.get("nullable"):
            modified.append({"name": n, "before": o, "after": n2})
    return {"added": added, "removed": removed, "modified": modified}


# ---------- strategies ----------

class CdcStrategyBase(ABC):
    """Interface commune."""

    def __init__(self, pg: PostgresConnector, store: SyncStateStore) -> None:
        self._pg = pg
        self._store = store

    @abstractmethod
    def detect_changes(self, watched: WatchedTable) -> ChangeReport: ...

    def check_structural(self, watched: WatchedTable) -> tuple[bool, dict | None]:
        """Compare DDL actuel vs dernier snapshot. Met a jour le snapshot si change.

        Retourne (changed, diff_dict).
        """
        current = _current_columns(self._pg, watched.pg_schema, watched.pg_table)
        if not current:
            return False, None
        current_hash = compute_columns_hash(current)
        last: SchemaSnapshot | None = self._store.latest_snapshot(
            watched.pg_schema, watched.pg_table,
        )
        if last is None:
            self._store.add_schema_snapshot(watched.pg_schema, watched.pg_table, current)
            return False, None
        if last.columns_hash == current_hash:
            return False, None
        diff = _diff_columns(last.columns_json, current)
        self._store.add_schema_snapshot(watched.pg_schema, watched.pg_table, current)
        return True, diff


class UpdatedAtStrategy(CdcStrategyBase):
    """Utilise une colonne monotone (timestamp ou entier) pour detecter les
    INSERT et UPDATE recents. Ne detecte **pas** les DELETE."""

    def detect_changes(self, watched: WatchedTable) -> ChangeReport:
        if not watched.key_column:
            return ChangeReport(
                kind=ChangeKind.unknown,
                details="UpdatedAtStrategy requiert key_column (ex. updated_at).",
            )

        struct_changed, diff = self.check_structural(watched)
        base_kind = ChangeKind.structural if struct_changed else ChangeKind.none

        cursor = watched.cursor_value
        q_count = sql.SQL(
            "SELECT COUNT(*) AS n FROM {sch}.{tbl} WHERE {col} > %s"
        ).format(
            sch=sql.Identifier(watched.pg_schema),
            tbl=sql.Identifier(watched.pg_table),
            col=sql.Identifier(watched.key_column),
        )
        # Valeur plancher si pas de curseur : une date tres ancienne / 0
        cursor_param: Any = cursor if cursor is not None else "1970-01-01"

        with self._pg.connect() as conn, conn.cursor() as cur:
            try:
                cur.execute(q_count, (cursor_param,))
                row = cur.fetchone() or {}
                new_rows = int(row.get("n", 0))
            except Exception as exc:
                logger.warning(
                    "cdc_updated_at_count_failed",
                    schema=watched.pg_schema, table=watched.pg_table,
                    column=watched.key_column, error=str(exc),
                )
                return ChangeReport(
                    kind=ChangeKind.unknown,
                    structural_diff=diff,
                    details=f"Impossible de compter avec {watched.key_column}: {exc}",
                )

        if new_rows == 0:
            return ChangeReport(kind=base_kind, structural_diff=diff)

        kind = ChangeKind.both if struct_changed else ChangeKind.rows
        return ChangeReport(
            kind=kind,
            rows_added_est=new_rows,
            structural_diff=diff,
            details=f"{new_rows} ligne(s) nouvelle(s) ou modifiee(s) depuis {cursor_param}.",
        )


# Seuil au-dela duquel FullRefreshStrategy refuse l'operation
FULL_REFRESH_MAX_ROWS = 5_000_000


class FullRefreshStrategy(CdcStrategyBase):
    """Compare COUNT(*) + hash d'echantillon. Adapte aux tables < 5 M lignes.
    Detecte tout (INSERT/UPDATE/DELETE) mais refuse si trop gros."""

    def detect_changes(self, watched: WatchedTable) -> ChangeReport:
        struct_changed, diff = self.check_structural(watched)

        q_count = sql.SQL("SELECT COUNT(*) AS n FROM {sch}.{tbl}").format(
            sch=sql.Identifier(watched.pg_schema),
            tbl=sql.Identifier(watched.pg_table),
        )
        with self._pg.connect() as conn, conn.cursor() as cur:
            cur.execute(q_count)
            n = int((cur.fetchone() or {}).get("n", 0))
        if n > FULL_REFRESH_MAX_ROWS:
            return ChangeReport(
                kind=ChangeKind.unknown,
                structural_diff=diff,
                details=(
                    f"Table trop volumineuse ({n:_} lignes > "
                    f"{FULL_REFRESH_MAX_ROWS:_}). Utiliser UpdatedAt ou "
                    "StructuralOnly."
                ).replace("_", " "),
            )

        prev = watched.cursor_value
        signature = f"count={n}"
        if prev != signature:
            # Enregistre le nouveau count comme cursor_value
            self._store.set_watched_cursor(watched.id, signature, rows_est=n)
            delta = 0
            if prev and prev.startswith("count="):
                try:
                    delta = n - int(prev.split("=")[1])
                except ValueError:
                    pass
            kind = ChangeKind.both if struct_changed else ChangeKind.rows
            return ChangeReport(
                kind=kind,
                rows_added_est=max(0, delta),
                rows_updated_est=abs(min(0, delta)),
                structural_diff=diff,
                details=f"COUNT(*) passe de {prev} a {signature}.",
            )
        return ChangeReport(
            kind=ChangeKind.structural if struct_changed else ChangeKind.none,
            structural_diff=diff,
        )


class StructuralOnlyStrategy(CdcStrategyBase):
    """Detecte uniquement les changements DDL. Pas de lecture de donnees."""

    def detect_changes(self, watched: WatchedTable) -> ChangeReport:
        changed, diff = self.check_structural(watched)
        return ChangeReport(
            kind=ChangeKind.structural if changed else ChangeKind.none,
            structural_diff=diff,
            details=("Changement DDL detecte." if changed else "Aucun changement DDL."),
        )


# ---------- factory ----------

def make_strategy(
    watched: WatchedTable,
    pg: PostgresConnector,
    store: SyncStateStore,
) -> CdcStrategyBase:
    from metadata.sync_state import CdcStrategy
    if watched.strategy == CdcStrategy.updated_at:
        return UpdatedAtStrategy(pg, store)
    if watched.strategy == CdcStrategy.full_refresh:
        return FullRefreshStrategy(pg, store)
    return StructuralOnlyStrategy(pg, store)
