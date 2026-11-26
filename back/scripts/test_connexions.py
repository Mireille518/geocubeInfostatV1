"""Test de bout en bout des connecteurs PostgreSQL et ClickHouse.

Utilise les classes du package core (donc valide exactement le chemin que
Streamlit emprunte). N'affiche jamais les mots de passe.

Usage :
    python scripts/test_connexions.py
    python scripts/test_connexions.py --ch-mode http   # force HTTP pour ce test,
                                                      # sans modifier .env
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Permettre `python scripts/test_connexions.py` depuis back/
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.logging import get_logger, setup_logging  # noqa: E402
from config.settings import ClickHouseMode, settings  # noqa: E402
from core.clickhouse_connector import make_client  # noqa: E402
from core.postgres_connector import PostgresConnector  # noqa: E402

setup_logging()
logger = get_logger("test_connexions")


def _mask(value: str, keep: int = 2) -> str:
    if not value:
        return "(vide)"
    if len(value) <= keep:
        return "*" * len(value)
    return value[:keep] + "*" * (len(value) - keep)


def test_postgres() -> bool:
    print("=" * 60)
    print("PostgreSQL / PostGIS")
    print("=" * 60)
    cfg = settings.postgres
    print(f"  host     : {cfg.host or '(vide)'}")
    print(f"  port     : {cfg.port}")
    print(f"  database : {cfg.database}")
    print(f"  user     : {cfg.user or '(vide)'}")
    print(f"  password : {'(defini)' if cfg.password.get_secret_value() else '(vide)'}")
    print()

    if not cfg.is_configured():
        print("  SKIP : configuration incomplete (PG_HOST, PG_USER, PG_DATABASE requis)")
        print()
        return False

    connector = PostgresConnector(cfg)
    status = connector.test_connection()
    if status.ok:
        print(f"  OK   : {status.message}")
        print(f"  version PG       : {status.server_version}")
        print(f"  base courante    : {status.current_database}")
        print(f"  utilisateur      : {status.current_user}")
        print(f"  PostGIS installe : {status.has_postgis} ({status.postgis_version or 'n/a'})")
        print(f"  nb schemas util. : {status.schemas_count}")

        # Test lecture pure : SELECT 1
        try:
            row = connector.fetch_one("SELECT 1 AS x")
            print(f"  SELECT 1         : {row}")
        except Exception as exc:
            print(f"  SELECT 1 KO      : {exc}")
            return False
        print()
        return True

    print(f"  ECHEC : {status.message}")
    print()
    return False


def test_clickhouse(force_mode: str | None) -> bool:
    print("=" * 60)
    print("ClickHouse")
    print("=" * 60)
    cfg = settings.clickhouse
    if force_mode:
        cfg = cfg.model_copy(update={"mode": ClickHouseMode(force_mode)})

    print(f"  mode     : {cfg.mode.value}")
    print(f"  host     : {cfg.host}")
    print(f"  port     : {cfg.port}")
    print(f"  database : {cfg.database}")
    print(f"  user     : {cfg.user}")
    print(f"  password : {'(defini)' if cfg.password.get_secret_value() else '(vide)'}")
    print()

    client = make_client(cfg)
    status = client.test_connection()

    if not status.ok:
        print(f"  ECHEC : {status.message}")
        print()
        return False

    print(f"  OK   : {status.message}")
    print(f"  version          : {status.server_version}")
    print(f"  base courante    : {status.current_database}")
    print(f"  uptime (s)       : {status.uptime_seconds}")
    print(f"  bases visibles   : {', '.join(status.databases) if status.databases else '(aucune)'}")

    if cfg.mode == ClickHouseMode.http:
        # Trois requetes lecture seule pour prouver un acces fonctionnel.
        try:
            v = client.execute("SELECT version() AS v")
            print(f"  SELECT version()      : {v[0]['v'] if v else '(vide)'}")
            d = client.execute("SELECT currentDatabase() AS d")
            print(f"  SELECT currentDatabase() : {d[0]['d'] if d else '(vide)'}")
            one = client.execute("SELECT 1 AS n")
            print(f"  SELECT 1              : {one[0]['n'] if one else '(vide)'}")
        except Exception as exc:
            print(f"  Requete lecture seule KO : {exc}")
            return False
    print()
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ch-mode",
        choices=["dryrun", "http"],
        default=None,
        help="Force le mode ClickHouse pour ce test uniquement (n'ecrit pas .env).",
    )
    args = parser.parse_args()

    pg_ok = test_postgres()
    ch_ok = test_clickhouse(args.ch_mode)

    print("=" * 60)
    print("Resume")
    print("=" * 60)
    print(f"  PostgreSQL : {'OK' if pg_ok else 'KO'}")
    print(f"  ClickHouse : {'OK' if ch_ok else 'KO'}")

    return 0 if (pg_ok and ch_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
