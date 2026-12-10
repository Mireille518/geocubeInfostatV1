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

    def create_table_from_dataframe(
        self,
        database: str,
        table: str,
        df: Any,  # pd.DataFrame
        order_by: str | None = None,
    ) -> list[tuple[str, str]]:
        """Cree une MergeTree dont les colonnes sont inferees des dtypes pandas.

        - Tous les types pandas sont Nullable(...) cote CH pour tolerer les NaN
          (pandas convertit tous les manquants en NaN, incompatible avec le
          type strict CH sans Nullable).
        - ORDER BY : si `order_by` est fourni et existe dans df, il est utilise.
          Sinon `ORDER BY tuple()` (pas d'ordre specifique, valide pour MergeTree).
        - IF NOT EXISTS : idempotent, pas de surprise si la table existe deja.
        - Retourne la liste [(col, ch_type)] pour tracabilite UI.
        """
        import pandas as pd  # import lazy
        ch_cols = infer_ch_schema(df)

        if order_by and order_by in df.columns:
            order_clause = _ident(order_by)
        else:
            order_clause = "tuple()"

        cols_sql = ",\n    ".join(
            f"{_ident(name)} {ch_type}" for name, ch_type in ch_cols
        )
        ddl = (
            f"CREATE TABLE IF NOT EXISTS {_ident(database)}.{_ident(table)} (\n"
            f"    {cols_sql}\n"
            f") ENGINE = MergeTree() ORDER BY {order_clause}"
        )
        logger.info(
            "clickhouse_create_table_from_df",
            database=database, table=table, n_columns=len(ch_cols),
        )
        self._exec(ddl)
        return ch_cols

    def table_exists(self, database: str, table: str) -> bool:
        """Verifie l'existence d'une table CH (simple SELECT dans system.tables)."""
        if not isinstance(self._client, HttpClient):
            return False  # dryrun : ne sait pas
        try:
            native = self._client._client_lazy()  # type: ignore[attr-defined]
            rows = native.query(
                "SELECT 1 FROM system.tables WHERE database=%(d)s AND name=%(t)s",
                parameters={"d": database, "t": table},
            ).result_rows
            return bool(rows)
        except Exception:
            return False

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


def infer_ch_schema(df: Any) -> list[tuple[str, str]]:
    """Infere un schema ClickHouse (Nullable) a partir des dtypes pandas.

    pandas -> ClickHouse :
      int8/int16/int32/int64 -> Nullable(Int*)
      uint*                  -> Nullable(UInt*)
      float32/float64        -> Nullable(Float*)
      bool                   -> Nullable(Bool)
      datetime64[ns]         -> Nullable(DateTime64(6))
      object / string        -> Nullable(String)
      category               -> Nullable(String)

    On utilise Nullable systematiquement car pandas represente les manquants
    en NaN meme dans les colonnes 'int', que CH stocke mal sans Nullable.
    Les noms de colonnes sont sanitises : les espaces et caracteres non
    alphanumeriques deviennent _ pour CH.
    """
    import pandas as pd  # import lazy
    import numpy as np

    _MAP: dict[str, str] = {
        "int8": "Int8", "int16": "Int16", "int32": "Int32", "int64": "Int64",
        "uint8": "UInt8", "uint16": "UInt16", "uint32": "UInt32", "uint64": "UInt64",
        "float32": "Float32", "float64": "Float64",
        "bool": "Bool",
        "object": "String", "string": "String",
        "datetime64[ns]": "DateTime64(6)",
        "datetime64[ns, UTC]": "DateTime64(6, 'UTC')",
        "category": "String",
    }

    result: list[tuple[str, str]] = []
    for col in df.columns:
        dtype_str = str(df[col].dtype)
        base = _MAP.get(dtype_str)
        if base is None:
            # Fallback resiliant : String couvre tout ce qu'on n'a pas identifie
            if dtype_str.startswith("datetime64"):
                base = "DateTime64(6)"
            elif dtype_str.startswith("int"):
                base = "Int64"
            elif dtype_str.startswith("uint"):
                base = "UInt64"
            elif dtype_str.startswith("float"):
                base = "Float64"
            else:
                base = "String"
        safe_name = _sanitize_column(str(col))
        result.append((safe_name, f"Nullable({base})"))
    return result


def _sanitize_column(name: str) -> str:
    """Nettoie un nom de colonne pour CH (espaces, accents, caracteres speciaux)."""
    return sanitize_ch_identifier(name, fallback="col")


def sanitize_ch_identifier(name: str, *, fallback: str = "db") -> str:
    """Nettoie un identifiant (base, table, colonne) pour ClickHouse.

    Regles :
      - normalisation NFKD + chute ASCII (les accents disparaissent : "Cafe" <- "Cafe")
      - caracteres non alphanumeriques remplaces par _
      - _ multiples fusionnes, _ de tete/queue enleves
      - prefixe _ si le resultat commence par un chiffre
      - fallback si le resultat est vide apres nettoyage

    Partage avec _sanitize_column : meme logique, mais exposition publique
    pour que les UIs (migration schema, migration table, synchro) puissent
    pre-remplir leur champ "base cible CH" depuis le nom du schema source.
    """
    if not name:
        return fallback
    import unicodedata
    nfkd = unicodedata.normalize("NFKD", str(name))
    ascii_name = nfkd.encode("ascii", "ignore").decode("ascii")
    out: list[str] = []
    prev_underscore = False
    for ch in ascii_name:
        if ch.isalnum():
            out.append(ch)
            prev_underscore = False
        else:
            if not prev_underscore and out:
                out.append("_")
                prev_underscore = True
    cleaned = "".join(out).strip("_")
    if cleaned and cleaned[0].isdigit():
        cleaned = "_" + cleaned
    return cleaned or fallback
