"""Chargement par lots dans ClickHouse.

S'appuie sur clickhouse-connect `insert(table, data, column_names)`.
Pour la Phase 4 (POC), on cree la table cible via un CREATE TABLE
IF NOT EXISTS genere depuis type_mapper. Pas d'ON CLUSTER, pas de
replication : MergeTree simple.

Deduplication minimale :
- ORDER BY = cle de pagination (order_by) => insertion idempotente
  seulement si combinee avec ReplacingMergeTree et OPTIMIZE FINAL.
  Pour le POC, on documente le risque et on expose une option
  `truncate_before` qui vide la table cible avant lancement.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from config.logging import get_logger
from core.clickhouse_connector import ClickHouseClient, HttpClient

logger = get_logger(__name__)


@dataclass
class LoadResult:
    rows_inserted: int
    duration_ms: int


class ClickHouseLoader:
    """Facade minimale pour creer la table cible et inserer des lots."""

    def __init__(self, client: ClickHouseClient) -> None:
        self._client = client

    def ensure_database(self, database: str) -> None:
        self._exec(f"CREATE DATABASE IF NOT EXISTS {_ident(database)}")

    def create_table(
        self,
        database: str,
        table: str,
        ch_columns: list[tuple[str, str]],
        order_by: str,
    ) -> None:
        """Cree table cible (MergeTree). Ne drop rien ; IF NOT EXISTS."""
        cols_sql = ",\n    ".join(f"{_ident(name)} {ch_type}" for name, ch_type in ch_columns)
        ddl = (
            f"CREATE TABLE IF NOT EXISTS {_ident(database)}.{_ident(table)} (\n"
            f"    {cols_sql}\n"
            f") ENGINE = MergeTree() ORDER BY {_ident(order_by)}"
        )
        logger.info("clickhouse_create_table", database=database, table=table)
        self._exec(ddl)

    def truncate_table(self, database: str, table: str) -> None:
        """TRUNCATE ciblant la table CIBLE uniquement (jamais la source).

        A n'appeler qu'apres une demande UI explicite de l'operateur.
        """
        logger.warning("clickhouse_truncate", database=database, table=table)
        self._exec(f"TRUNCATE TABLE IF EXISTS {_ident(database)}.{_ident(table)}")

    def insert_batch(
        self,
        database: str,
        table: str,
        columns: list[str],
        rows: list[list[Any]],
    ) -> LoadResult:
        if not rows:
            return LoadResult(rows_inserted=0, duration_ms=0)

        start = time.monotonic()
        if isinstance(self._client, HttpClient):
            native = self._client._client_lazy()  # type: ignore[attr-defined]
            native.insert(
                table=table,
                data=rows,
                column_names=columns,
                database=database,
            )
        else:
            # DryRun : journalise sans inserer.
            sample = rows[0] if rows else []
            logger.info(
                "clickhouse_dryrun_insert",
                database=database,
                table=table,
                rows=len(rows),
                columns=columns,
                sample=sample,
            )
        duration_ms = int((time.monotonic() - start) * 1000)
        return LoadResult(rows_inserted=len(rows), duration_ms=duration_ms)

    def insert_from_dataframe(
        self,
        database: str,
        table: str,
        df: Any,  # pd.DataFrame (import lazy pour alleger loader.py)
    ) -> LoadResult:
        """Insere un DataFrame complet.

        Utile pour l'import de fichiers (CSV, JSON, ...). Le DataFrame doit
        deja tenir en RAM : l'appelant est responsable du chunking.
        """
        if df is None or len(df) == 0:
            return LoadResult(rows_inserted=0, duration_ms=0)
        start = time.monotonic()
        if isinstance(self._client, HttpClient):
            native = self._client._client_lazy()  # type: ignore[attr-defined]
            native.insert_df(table=table, df=df, database=database)
        else:
            logger.info(
                "clickhouse_dryrun_insert_df",
                database=database, table=table,
                rows=len(df), columns=list(df.columns),
            )
        return LoadResult(
            rows_inserted=len(df),
            duration_ms=int((time.monotonic() - start) * 1000),
        )

    def create_table_replacing(
        self,
        database: str,
        table: str,
        ch_columns: list[tuple[str, str]],
        order_by: str,
        version_column: str | None = None,
    ) -> None:
        """Cree une table ReplacingMergeTree (gere UPDATE via version)."""
        cols_sql = ",\n    ".join(f"{_ident(name)} {ch_type}" for name, ch_type in ch_columns)
        ver = f"({_ident(version_column)})" if version_column else ""
        ddl = (
            f"CREATE TABLE IF NOT EXISTS {_ident(database)}.{_ident(table)} (\n"
            f"    {cols_sql}\n"
            f") ENGINE = ReplacingMergeTree{ver} ORDER BY {_ident(order_by)}"
        )
        logger.info(
            "clickhouse_create_table_replacing",
            database=database, table=table, version_column=version_column,
        )
        self._exec(ddl)

    def _exec(self, query: str) -> None:
        if isinstance(self._client, HttpClient):
            native = self._client._client_lazy()  # type: ignore[attr-defined]
            native.command(query)
        else:
            logger.info("clickhouse_dryrun_exec", query=query)


def _ident(name: str) -> str:
    """Quote un identifiant ClickHouse (backtick)."""
    safe = name.replace("`", "``")
    return f"`{safe}`"
