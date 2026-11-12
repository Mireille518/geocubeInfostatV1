"""Connecteur PostgreSQL/PostGIS en lecture seule.

Hypotheses :
- La base source (GeoCube) ne doit jamais etre modifiee.
- Toutes les sessions ouvertes par ce module forcent READ ONLY.
- psycopg 3 est utilise directement (pas d'ORM) pour pouvoir exploiter
  les curseurs serveur en phase 5 (streaming).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from config.logging import get_logger
from config.settings import PostgresSettings

logger = get_logger(__name__)


@dataclass(frozen=True)
class PgConnectionStatus:
    ok: bool
    server_version: str | None = None
    current_database: str | None = None
    current_user: str | None = None
    has_postgis: bool = False
    postgis_version: str | None = None
    schemas_count: int = 0
    message: str = ""


class PostgresConnector:
    """Encapsule les operations de lecture sur la base source."""

    def __init__(self, cfg: PostgresSettings) -> None:
        self._cfg = cfg

    def _build_conninfo(self) -> str:
        return psycopg.conninfo.make_conninfo(
            host=self._cfg.host,
            port=self._cfg.port,
            dbname=self._cfg.database,
            user=self._cfg.user,
            password=self._cfg.password.get_secret_value(),
            connect_timeout=self._cfg.connect_timeout,
            application_name=self._cfg.application_name,
        )

    def connect(self) -> psycopg.Connection:
        """Ouvre une connexion READ ONLY.

        Note : le mode read-only est active via SET TRANSACTION, pas via la
        config serveur. Toute tentative d'ecriture levera une erreur PG.
        """
        if not self._cfg.is_configured():
            raise ValueError(
                "Configuration PostgreSQL incomplete : "
                "PG_HOST, PG_USER et PG_DATABASE sont obligatoires."
            )

        conn = psycopg.connect(self._build_conninfo(), row_factory=dict_row)
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute("SET default_transaction_read_only = on")
            if self._cfg.statement_timeout and self._cfg.statement_timeout > 0:
                cur.execute(
                    sql.SQL("SET statement_timeout = {}").format(
                        sql.Literal(self._cfg.statement_timeout)
                    )
                )
        conn.commit()
        logger.debug(
            "postgres_connected",
            host=self._cfg.host,
            port=self._cfg.port,
            database=self._cfg.database,
            user=self._cfg.user,
        )
        return conn

    def test_connection(self) -> PgConnectionStatus:
        """Teste la connexion et renvoie un diagnostic sans exposer de secrets."""
        if not self._cfg.is_configured():
            return PgConnectionStatus(
                ok=False,
                message="Configuration incomplete : hote, utilisateur et base sont requis.",
            )
        try:
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("SELECT version(), current_database(), current_user")
                row = cur.fetchone() or {}
                version = str(row.get("version", ""))

                cur.execute(
                    "SELECT installed_version "
                    "FROM pg_available_extensions WHERE name = 'postgis'"
                )
                r = cur.fetchone() or {}
                postgis_version = r.get("installed_version")

                cur.execute(
                    "SELECT count(*) AS n "
                    "FROM information_schema.schemata "
                    "WHERE schema_name NOT IN ('pg_catalog','information_schema') "
                    "  AND schema_name NOT LIKE 'pg_%'"
                )
                schemas_count = int((cur.fetchone() or {}).get("n", 0))

                return PgConnectionStatus(
                    ok=True,
                    server_version=version.split(" on ")[0] if version else None,
                    current_database=row.get("current_database"),
                    current_user=row.get("current_user"),
                    has_postgis=postgis_version is not None,
                    postgis_version=postgis_version,
                    schemas_count=schemas_count,
                    message="Connexion reussie.",
                )
        except Exception as exc:
            logger.warning("postgres_test_failed", error=str(exc))
            return PgConnectionStatus(ok=False, message=f"Echec : {exc}")

    def fetch_one(self, query: str, params: tuple[Any, ...] | None = None) -> dict | None:
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchone()
