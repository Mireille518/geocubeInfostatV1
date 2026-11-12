"""Connecteur ClickHouse.

Deux implementations derriere la meme interface ClickHouseClient :
- HttpClient : connexion reelle via clickhouse-connect (HTTP ou HTTPS).
- DryRunClient : simule les reponses, journalise les requetes sans les
  executer. Permet de developper tant qu'aucune instance CH n'est dispo.

Le choix se fait a l'execution via la variable d'env CH_MODE.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from config.logging import get_logger
from config.settings import ClickHouseMode, ClickHouseSettings

logger = get_logger(__name__)


@dataclass(frozen=True)
class ChConnectionStatus:
    ok: bool
    mode: str = ""
    server_version: str | None = None
    uptime_seconds: int | None = None
    current_database: str | None = None
    databases: list[str] = field(default_factory=list)
    message: str = ""


class ClickHouseClient(ABC):
    """Interface commune aux implementations HTTP et DryRun."""

    mode: str = ""

    @abstractmethod
    def test_connection(self) -> ChConnectionStatus: ...

    @abstractmethod
    def ping(self) -> bool: ...

    @abstractmethod
    def execute(self, query: str) -> list[dict]: ...


class HttpClient(ClickHouseClient):
    """Connexion reelle via clickhouse-connect."""

    mode = "http"

    def __init__(self, cfg: ClickHouseSettings) -> None:
        self._cfg = cfg
        self._client = None

    def _client_lazy(self):
        if self._client is None:
            import clickhouse_connect
            self._client = clickhouse_connect.get_client(
                host=self._cfg.host,
                port=self._cfg.port,
                username=self._cfg.user,
                password=self._cfg.password.get_secret_value(),
                database=self._cfg.database,
                secure=self._cfg.secure,
                connect_timeout=self._cfg.connect_timeout,
            )
        return self._client

    def test_connection(self) -> ChConnectionStatus:
        try:
            client = self._client_lazy()
            version = client.server_version
            uptime = client.command("SELECT uptime()")
            current_db = client.command("SELECT currentDatabase()")
            dbs_rows = client.query("SHOW DATABASES").result_rows
            databases = [r[0] for r in dbs_rows]
            return ChConnectionStatus(
                ok=True,
                mode=self.mode,
                server_version=str(version),
                uptime_seconds=int(uptime) if uptime is not None else None,
                current_database=str(current_db) if current_db else None,
                databases=databases,
                message="Connexion reussie.",
            )
        except Exception as exc:
            logger.warning("clickhouse_test_failed", error=str(exc))
            return ChConnectionStatus(ok=False, mode=self.mode, message=f"Echec : {exc}")

    def ping(self) -> bool:
        try:
            return self._client_lazy().ping()
        except Exception:
            return False

    def execute(self, query: str) -> list[dict]:
        client = self._client_lazy()
        res = client.query(query)
        cols = res.column_names
        return [dict(zip(cols, row, strict=True)) for row in res.result_rows]


class DryRunClient(ClickHouseClient):
    """Simule les appels ClickHouse et journalise les requetes."""

    mode = "dryrun"

    def __init__(self, cfg: ClickHouseSettings) -> None:
        self._cfg = cfg
        self._queries: list[str] = []

    def test_connection(self) -> ChConnectionStatus:
        logger.info(
            "clickhouse_dryrun_test",
            host=self._cfg.host,
            port=self._cfg.port,
            database=self._cfg.database,
        )
        return ChConnectionStatus(
            ok=True,
            mode=self.mode,
            server_version="dryrun (aucune instance reelle contactee)",
            current_database=self._cfg.database,
            databases=[self._cfg.database],
            message=(
                "Mode DryRun actif : les requetes sont journalisees sans etre executees. "
                "Passer CH_MODE=http et redemarrer pour viser une vraie instance."
            ),
        )

    def ping(self) -> bool:
        return True

    def execute(self, query: str) -> list[dict]:
        self._queries.append(query)
        logger.info("clickhouse_dryrun_query", query=query)
        return []

    @property
    def queries(self) -> list[str]:
        return list(self._queries)


def make_client(cfg: ClickHouseSettings) -> ClickHouseClient:
    """Fabrique le client correspondant au mode configure."""
    if cfg.mode == ClickHouseMode.http:
        return HttpClient(cfg)
    return DryRunClient(cfg)
