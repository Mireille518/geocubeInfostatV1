"""Tests de chargement de la configuration (pydantic-settings).

Verifie :
  - les sous-settings lisent bien un fichier .env local
  - les prefixes PG_, CH_, SSH_ s'appliquent
  - les mots de passe (SecretStr) ne fuient pas dans repr/str
  - --ch-mode http (surcharge in-memory via model_copy) ne modifie pas .env
  - une configuration PG incomplete est detectee proprement
"""
from __future__ import annotations

from pathlib import Path

import pytest


_ENV_CONTENT = """\
APP_ENV=dev
LOG_LEVEL=INFO
LOG_DIR=./logs

PG_HOST=db.example.local
PG_PORT=5433
PG_DATABASE=geocube
PG_USER=reader
PG_PASSWORD=super-pwd-abc123
PG_SCHEMA=public
PG_APPLICATION_NAME=geocube-tests

SSH_TUNNEL_ENABLED=true
SSH_HOST=bastion.example.local
SSH_USER=ops

CH_MODE=dryrun
CH_HOST=172.17.114.32
CH_PORT=8123
CH_USER=default
CH_PASSWORD=ch-secret-xyz
CH_DATABASE=geocube

BATCH_SIZE_DEFAULT=50000
"""


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    f = tmp_path / ".env"
    f.write_text(_ENV_CONTENT, encoding="utf-8")
    return f


def _clear_env(monkeypatch) -> None:
    """Empeche les vraies variables d'env (ou le .env du projet) de polluer
    le test : pydantic-settings donne priorite a l'env sur env_file."""
    for key in ("PG_HOST", "PG_PORT", "PG_DATABASE", "PG_USER", "PG_PASSWORD",
                "PG_SCHEMA", "PG_APPLICATION_NAME",
                "SSH_TUNNEL_ENABLED", "SSH_HOST", "SSH_USER",
                "CH_MODE", "CH_HOST", "CH_PORT", "CH_USER", "CH_PASSWORD",
                "CH_DATABASE", "BATCH_SIZE_DEFAULT",
                "APP_ENV", "LOG_LEVEL", "LOG_DIR"):
        monkeypatch.delenv(key, raising=False)


def test_postgres_settings_read_env(env_file, monkeypatch):
    _clear_env(monkeypatch)
    from config.settings import PostgresSettings
    pg = PostgresSettings(_env_file=env_file)
    assert pg.host == "db.example.local"
    assert pg.port == 5433
    assert pg.user == "reader"
    assert pg.database == "geocube"
    assert pg.schema_name == "public"
    assert pg.application_name == "geocube-tests"
    assert pg.is_configured() is True


def test_clickhouse_settings_read_env(env_file, monkeypatch):
    _clear_env(monkeypatch)
    from config.settings import ClickHouseMode, ClickHouseSettings
    ch = ClickHouseSettings(_env_file=env_file)
    assert ch.mode == ClickHouseMode.dryrun
    assert ch.host == "172.17.114.32"
    assert ch.port == 8123
    assert ch.user == "default"
    assert ch.database == "geocube"


def test_ssh_settings_read_env(env_file, monkeypatch):
    _clear_env(monkeypatch)
    from config.settings import SshTunnelSettings
    ssh = SshTunnelSettings(_env_file=env_file)
    assert ssh.tunnel_enabled is True
    assert ssh.host == "bastion.example.local"
    assert ssh.user == "ops"


def test_migration_settings_read_env(env_file, monkeypatch):
    _clear_env(monkeypatch)
    from config.settings import MigrationSettings
    m = MigrationSettings(_env_file=env_file)
    assert m.batch_size_default == 50_000


def test_secrets_never_exposed_in_repr(env_file, monkeypatch):
    _clear_env(monkeypatch)
    from config.settings import ClickHouseSettings, PostgresSettings
    pg = PostgresSettings(_env_file=env_file)
    ch = ClickHouseSettings(_env_file=env_file)

    assert "super-pwd-abc123" not in repr(pg)
    assert "super-pwd-abc123" not in str(pg)
    assert "super-pwd-abc123" not in repr(pg.password)
    assert "ch-secret-xyz" not in repr(ch)
    assert "ch-secret-xyz" not in str(ch)
    assert "ch-secret-xyz" not in repr(ch.password)

    # Les secrets restent accessibles pour les connecteurs via get_secret_value().
    assert pg.password.get_secret_value() == "super-pwd-abc123"
    assert ch.password.get_secret_value() == "ch-secret-xyz"


def test_secrets_not_in_dsn_default(env_file, monkeypatch):
    _clear_env(monkeypatch)
    from config.settings import PostgresSettings
    pg = PostgresSettings(_env_file=env_file)
    dsn = pg.dsn()
    assert "super-pwd-abc123" not in dsn
    assert "***" in dsn
    assert "super-pwd-abc123" in pg.dsn(include_password=True)


def test_ch_mode_override_does_not_touch_env(env_file, monkeypatch):
    _clear_env(monkeypatch)
    from config.settings import ClickHouseMode, ClickHouseSettings
    ch = ClickHouseSettings(_env_file=env_file)
    before = ch.model_dump()
    overridden = ch.model_copy(update={"mode": ClickHouseMode.http})
    assert overridden.mode == ClickHouseMode.http
    # L'instance d'origine est intacte.
    assert ch.mode == ClickHouseMode.dryrun
    assert ch.model_dump() == before
    # Le fichier .env n'est pas modifie.
    content = env_file.read_text(encoding="utf-8")
    assert "CH_MODE=dryrun" in content
    assert "CH_MODE=http" not in content


def test_incomplete_pg_config_detected(tmp_path, monkeypatch):
    _clear_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text("CH_HOST=localhost\n", encoding="utf-8")

    from config.settings import PostgresSettings
    pg = PostgresSettings(_env_file=env_file)
    assert pg.is_configured() is False


def test_logging_masks_secrets(env_file, monkeypatch):
    """Le processor de logging masque les mots de passe des valeurs renseignees."""
    _clear_env(monkeypatch)
    from config.logging import _mask_secrets
    event = {
        "event": "pg_connect",
        "password": "super-pwd-abc123",
        "dsn": "postgresql://reader:super-pwd-abc123@db.example.local:5433/geocube",
    }
    masked = _mask_secrets(None, None, dict(event))
    assert masked["password"] != "super-pwd-abc123"
    assert "super-pwd-abc123" not in masked["dsn"]
