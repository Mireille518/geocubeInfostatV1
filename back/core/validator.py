"""Validation post-migration : compare la source PG et la cible CH.

Trois niveaux :
  - COUNT(*) : identique attendu (dans la plage migree)
  - sommes / min / max sur colonnes numeriques : detecte les pertes
  - echantillon aleatoire : compare 10 lignes par cle sur les deux cotes

Operations LECTURE SEULE uniquement. Aucune modification de la source.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import sql

from config.logging import get_logger
from core.clickhouse_connector import ClickHouseClient
from core.postgres_connector import PostgresConnector

logger = get_logger(__name__)


@dataclass
class CountComparison:
    pg_count: int
    ch_count: int
    @property
    def ok(self) -> bool:
        return self.pg_count == self.ch_count


@dataclass
class ColumnStat:
    column: str
    pg_min: Any
    pg_max: Any
    pg_sum: Any
    ch_min: Any
    ch_max: Any
    ch_sum: Any
    @property
    def ok(self) -> bool:
        return (self.pg_min == self.ch_min
                and self.pg_max == self.ch_max
                and _approx_eq(self.pg_sum, self.ch_sum))


@dataclass
class SampleDiff:
    key: Any
    column: str
    pg_value: Any
    ch_value: Any


@dataclass
class ValidationReport:
    count: CountComparison
    stats: list[ColumnStat]
    sample_diffs: list[SampleDiff]  # vide si tout correspond
    pg_scope_sql: str                # clause WHERE appliquee cote PG (pour tracabilite)
    @property
    def ok(self) -> bool:
        return self.count.ok and all(s.ok for s in self.stats) and not self.sample_diffs


def _approx_eq(a, b, tol: float = 1e-6) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(a)))
    except (TypeError, ValueError):
        return a == b


class MigrationValidator:
    """Compare les deux cotes d'une migration ciblee sur une plage de cles."""

    def __init__(self, pg: PostgresConnector, ch: ClickHouseClient) -> None:
        self._pg = pg
        self._ch = ch

    def validate(
        self,
        pg_schema: str,
        pg_table: str,
        ch_database: str,
        ch_table: str,
        order_by: str,
        max_key: str | None,      # cle maximale migree (exclusive: <=)
        numeric_columns: list[str],
        sample_keys: list[Any] | None = None,
    ) -> ValidationReport:
        # Clause de perimetre PG : on compare uniquement ce qui a ete migre.
        if max_key is not None:
            pg_scope = sql.SQL("WHERE {col} <= %s").format(col=sql.Identifier(order_by))
            pg_params = (_coerce_key(max_key),)
            # Cote ClickHouse : comparaison texte-vs-texte pour tolerer
            # les cles stockees sous des types varies (int, uuid, date...).
            ch_where = f"WHERE toString(`{order_by}`) <= '{_escape(max_key)}'"
            scope_desc = f"WHERE {order_by} <= '{max_key}'"
        else:
            pg_scope = sql.SQL("")
            pg_params = ()
            ch_where = ""
            scope_desc = "(toute la table)"

        # 1. COUNT(*)
        count_pg = self._count_pg(pg_schema, pg_table, pg_scope, pg_params)
        count_ch = self._count_ch(ch_database, ch_table, ch_where)
        count_cmp = CountComparison(pg_count=count_pg, ch_count=count_ch)

        # 2. Stats colonnes numeriques
        stats: list[ColumnStat] = []
        for col in numeric_columns:
            pg_stat = self._stat_pg(pg_schema, pg_table, col, pg_scope, pg_params)
            ch_stat = self._stat_ch(ch_database, ch_table, col, ch_where)
            stats.append(ColumnStat(
                column=col,
                pg_min=pg_stat["min"], pg_max=pg_stat["max"], pg_sum=pg_stat["sum"],
                ch_min=ch_stat["min"], ch_max=ch_stat["max"], ch_sum=ch_stat["sum"],
            ))

        # 3. Echantillon
        diffs: list[SampleDiff] = []
        if sample_keys:
            diffs = self._sample_diff(
                pg_schema, pg_table, ch_database, ch_table,
                order_by, sample_keys, numeric_columns,
            )

        return ValidationReport(
            count=count_cmp,
            stats=stats,
            sample_diffs=diffs,
            pg_scope_sql=scope_desc,
        )

    # ---------- details ----------

    def _count_pg(self, schema: str, table: str, where: sql.Composed, params: tuple) -> int:
        q = sql.SQL("SELECT count(*) AS n FROM {}.{} {}").format(
            sql.Identifier(schema), sql.Identifier(table), where
        )
        with self._pg.connect() as conn, conn.cursor() as cur:
            cur.execute(q, params)
            row = cur.fetchone() or {}
            return int(row.get("n", 0))

    def _count_ch(self, database: str, table: str, where: str) -> int:
        q = f"SELECT count(*) AS n FROM `{database}`.`{table}` {where}"
        rows = self._ch.execute(q)
        return int(rows[0]["n"]) if rows else 0

    def _stat_pg(self, schema: str, table: str, col: str,
                 where: sql.Composed, params: tuple) -> dict:
        q = sql.SQL(
            "SELECT min({c}) AS min_v, max({c}) AS max_v, sum({c}) AS sum_v "
            "FROM {s}.{t} {w}"
        ).format(
            c=sql.Identifier(col), s=sql.Identifier(schema),
            t=sql.Identifier(table), w=where,
        )
        with self._pg.connect() as conn, conn.cursor() as cur:
            cur.execute(q, params)
            row = cur.fetchone() or {}
            return {"min": row.get("min_v"), "max": row.get("max_v"), "sum": row.get("sum_v")}

    def _stat_ch(self, database: str, table: str, col: str, where: str) -> dict:
        q = (
            f"SELECT min(`{col}`) AS min_v, max(`{col}`) AS max_v, "
            f"sum(`{col}`) AS sum_v FROM `{database}`.`{table}` {where}"
        )
        rows = self._ch.execute(q)
        if not rows:
            return {"min": None, "max": None, "sum": None}
        r = rows[0]
        return {"min": r.get("min_v"), "max": r.get("max_v"), "sum": r.get("sum_v")}

    def _sample_diff(
        self,
        pg_schema: str, pg_table: str,
        ch_database: str, ch_table: str,
        order_by: str,
        sample_keys: list[Any],
        numeric_columns: list[str],
    ) -> list[SampleDiff]:
        if not sample_keys or not numeric_columns:
            return []
        placeholders = sql.SQL(",").join([sql.Placeholder()] * len(sample_keys))
        cols_sql = sql.SQL(",").join([sql.Identifier(c) for c in numeric_columns])
        q_pg = sql.SQL(
            "SELECT {ob}, {cols} FROM {s}.{t} WHERE {ob} IN ({ph}) ORDER BY {ob}"
        ).format(
            ob=sql.Identifier(order_by), cols=cols_sql,
            s=sql.Identifier(pg_schema), t=sql.Identifier(pg_table),
            ph=placeholders,
        )
        with self._pg.connect() as conn, conn.cursor() as cur:
            cur.execute(q_pg, tuple(sample_keys))
            pg_rows = {r[order_by]: r for r in cur.fetchall()}

        keys_ch = ",".join(f"'{_escape(str(k))}'" for k in sample_keys)
        ch_cols = ",".join(f"`{c}`" for c in numeric_columns)
        q_ch = (
            f"SELECT `{order_by}`, {ch_cols} FROM `{ch_database}`.`{ch_table}` "
            f"WHERE toString(`{order_by}`) IN ({keys_ch}) ORDER BY `{order_by}`"
        )
        ch_rows_raw = self._ch.execute(q_ch)
        ch_rows = {r[order_by]: r for r in ch_rows_raw}

        diffs: list[SampleDiff] = []
        for k in sample_keys:
            pg_r = pg_rows.get(k)
            ch_r = ch_rows.get(k)
            if pg_r is None or ch_r is None:
                diffs.append(SampleDiff(
                    key=k, column="(ligne absente)",
                    pg_value=pg_r is not None, ch_value=ch_r is not None,
                ))
                continue
            for c in numeric_columns:
                if not _approx_eq(pg_r.get(c), ch_r.get(c)):
                    diffs.append(SampleDiff(
                        key=k, column=c,
                        pg_value=pg_r.get(c), ch_value=ch_r.get(c),
                    ))
        return diffs


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace("'", "\\'")


def _coerce_key(value):
    """Convertit une cle texte vers son type Python probable."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    return value
