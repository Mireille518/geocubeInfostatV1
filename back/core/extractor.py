"""Extraction par lots depuis PostgreSQL.

S'appuie sur un curseur serveur (nomme) de psycopg 3 : la base ne
materialise pas tout le resultat en RAM cote serveur, et le client
recupere les lignes par itermany(batch_size).

Deux modes :
- key-paged : repose sur une colonne cle stable (PK, ou colonne
  monotone) ; recommande pour les gros volumes et la reprise.
- offset  : fallback si aucune cle n'est disponible (plus lent sur
  gros volumes, mais fonctionne toujours).

Pour la Phase 4 (POC), on reste sur des tables relationnelles plates :
pas de geometrie, pas de raster. Les binaires PG (bytea), les JSON et
les types complexes sont renvoyes tels quels et seront traites par le
transformer.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

import psycopg
from psycopg import sql

from config.logging import get_logger
from core.postgres_connector import PostgresConnector

logger = get_logger(__name__)


def _coerce_cursor(value: str):
    """Essaie de rendre son type d'origine a une cle stockee en texte.

    PostgreSQL rejette `col_int > '42'` si la colonne est un entier et
    le parametre une chaine : on tente int, puis float, puis on laisse
    la chaine telle quelle (cas des UUID, dates ISO, etc.).
    """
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


@dataclass
class ExtractedBatch:
    index: int               # numero du lot, 0-indexe
    rows: list[dict]         # lignes converties en dicts
    columns: list[str]       # ordre des colonnes
    checkpoint_key: str | None  # valeur de order_by sur la derniere ligne (str)


class TableExtractor:
    """Extrait une table PG par lots, en lecture seule."""

    def __init__(self, connector: PostgresConnector) -> None:
        self._connector = connector

    def count_rows(self, schema: str, table: str) -> int:
        q = sql.SQL("SELECT count(*) AS n FROM {}.{}").format(
            sql.Identifier(schema), sql.Identifier(table)
        )
        with self._connector.connect() as conn, conn.cursor() as cur:
            cur.execute(q)
            row = cur.fetchone() or {}
            return int(row.get("n", 0))

    def iter_batches_key_paged(
        self,
        schema: str,
        table: str,
        order_by: str,
        batch_size: int,
        start_after: str | None = None,
        max_rows: int | None = None,
    ) -> Iterator[ExtractedBatch]:
        """Itere en pagination par cle (recommande).

        La requete est : SELECT * FROM {schema}.{table}
                         WHERE {order_by} > start_after
                         ORDER BY {order_by}
                         LIMIT batch_size

        Repete jusqu'a epuisement ou max_rows atteint.
        """
        if batch_size <= 0:
            raise ValueError("batch_size doit etre > 0")

        total_sent = 0
        cursor_value: str | None = start_after
        batch_index = 0

        while True:
            remaining = None if max_rows is None else max_rows - total_sent
            if remaining is not None and remaining <= 0:
                return
            limit = batch_size if remaining is None else min(batch_size, remaining)

            where = sql.SQL("")
            params: tuple = ()
            if cursor_value is not None:
                where = sql.SQL("WHERE {col} > %s").format(col=sql.Identifier(order_by))
                params = (_coerce_cursor(cursor_value),)

            query = sql.SQL(
                "SELECT * FROM {sch}.{tbl} {where} ORDER BY {col} LIMIT %s"
            ).format(
                sch=sql.Identifier(schema),
                tbl=sql.Identifier(table),
                where=where,
                col=sql.Identifier(order_by),
            )

            with self._connector.connect() as conn, conn.cursor() as cur:
                cur.execute(query, params + (limit,))
                rows = cur.fetchall()
                cols = [d.name for d in cur.description] if cur.description else []

            if not rows:
                return

            last_key = rows[-1].get(order_by)
            cursor_value = str(last_key) if last_key is not None else cursor_value
            total_sent += len(rows)
            yield ExtractedBatch(
                index=batch_index,
                rows=rows,
                columns=cols,
                checkpoint_key=str(last_key) if last_key is not None else None,
            )
            batch_index += 1
            if len(rows) < limit:
                return

    def iter_batches_offset(
        self,
        schema: str,
        table: str,
        batch_size: int,
        start_offset: int = 0,
        max_rows: int | None = None,
        order_by: str | None = None,
    ) -> Iterator[ExtractedBatch]:
        """Itere avec OFFSET/LIMIT (fallback).

        Deconseille sur grosses tables : OFFSET N oblige PG a scanner
        et jeter N lignes. A reserver aux petites tables de reference.
        """
        if batch_size <= 0:
            raise ValueError("batch_size doit etre > 0")

        total_sent = 0
        offset = start_offset
        batch_index = 0

        order = (
            sql.SQL("ORDER BY {col}").format(col=sql.Identifier(order_by))
            if order_by else sql.SQL("")
        )

        while True:
            remaining = None if max_rows is None else max_rows - total_sent
            if remaining is not None and remaining <= 0:
                return
            limit = batch_size if remaining is None else min(batch_size, remaining)

            query = sql.SQL(
                "SELECT * FROM {sch}.{tbl} {order} LIMIT %s OFFSET %s"
            ).format(
                sch=sql.Identifier(schema),
                tbl=sql.Identifier(table),
                order=order,
            )

            with self._connector.connect() as conn, conn.cursor() as cur:
                cur.execute(query, (limit, offset))
                rows = cur.fetchall()
                cols = [d.name for d in cur.description] if cur.description else []

            if not rows:
                return

            yield ExtractedBatch(
                index=batch_index,
                rows=rows,
                columns=cols,
                checkpoint_key=str(offset + len(rows)),
            )
            offset += len(rows)
            total_sent += len(rows)
            batch_index += 1
            if len(rows) < limit:
                return
