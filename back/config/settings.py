"""Configuration typee de l'application.

Charge les variables d'environnement depuis .env via pydantic-settings.
Valide les types a l'import. Masque les mots de passe (SecretStr) : ils
ne peuvent pas apparaitre dans un repr ou un log accidentellement.
"""
from __future__ import annotations

from enum import Enum
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# IMPORTANT : chaque sous-classe BaseSettings doit declarer env_file,
# sinon elle ignore .env et retombe sur les defauts. pydantic-settings
# ne propage pas env_file de la classe parent aux sous-modeles instancies
# par default_factory.
_ENV_FILE = PROJECT_ROOT / ".env"
# utf-8-sig : tolere les .env sauvegardes avec BOM par des editeurs Windows
# (Notepad). Un .env commencant par "﻿" est silencieusement rejete par
# pydantic-settings avec encoding="utf-8", ce qui fait tomber tous les
# settings sur leurs defauts hardcodes (bug historique difficile a diagnostiquer).
_ENV_ENCODING = "utf-8-sig"


class AppEnv(str, Enum):
    dev = "dev"
    preprod = "preprod"
    prod = "prod"


class ClickHouseMode(str, Enum):
    dryrun = "dryrun"
    http = "http"


class PostgresSettings(BaseSettings):
    """Connexion a la base source GeoCube (PostgreSQL/PostGIS)."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding=_ENV_ENCODING,
        env_prefix="PG_",
        extra="ignore",
    )

    host: str = ""
    port: int = 5432
    database: str = "geocube"
    user: str = ""
    password: SecretStr = SecretStr("")
    schema_name: str = Field(default="public", alias="PG_SCHEMA")
    connect_timeout: int = 10
    statement_timeout: int = 0
    application_name: str = "geocube-migration"

    def dsn(self, include_password: bool = False) -> str:
        """Retourne une URL de connexion psycopg, sans mot de passe par defaut."""
        pwd = self.password.get_secret_value() if include_password else "***"
        return (
            f"postgresql://{self.user}:{pwd}@{self.host}:{self.port}/{self.database}"
            f"?application_name={self.application_name}"
        )

    def is_configured(self) -> bool:
        return bool(self.host and self.user and self.database)


class SshTunnelSettings(BaseSettings):
    """Tunnel SSH optionnel vers la base source."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding=_ENV_ENCODING,
        env_prefix="SSH_",
        extra="ignore",
    )

    tunnel_enabled: bool = Field(default=False, alias="SSH_TUNNEL_ENABLED")
    host: str = ""
    port: int = 22
    user: str = ""
    private_key_path: str = ""
    private_key_passphrase: SecretStr = SecretStr("")


class ClickHouseSettings(BaseSettings):
    """Connexion a la base cible ClickHouse."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding=_ENV_ENCODING,
        env_prefix="CH_",
        extra="ignore",
    )

    mode: ClickHouseMode = ClickHouseMode.dryrun
    host: str = "localhost"
    port: int = 8123
    secure: bool = False
    database: str = "geocube"
    user: str = "default"
    password: SecretStr = SecretStr("")
    connect_timeout: int = 10

    def http_url(self) -> str:
        scheme = "https" if self.secure else "http"
        return f"{scheme}://{self.host}:{self.port}"


class MigrationSettings(BaseSettings):
    """Parametres du moteur de migration (lots, retries, etat)."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding=_ENV_ENCODING,
        extra="ignore",
    )

    batch_size_default: int = Field(default=100_000, alias="BATCH_SIZE_DEFAULT")
    batch_size_geo: int = Field(default=25_000, alias="BATCH_SIZE_GEO")
    max_retries: int = Field(default=3, alias="MAX_RETRIES")
    state_db_path: Path = Field(
        default=PROJECT_ROOT / "metadata" / "migration.db",
        alias="STATE_DB_PATH",
    )
    staging_dir: Path | None = Field(default=None, alias="STAGING_DIR")

    @field_validator("state_db_path", mode="before")
    @classmethod
    def _resolve_state_path(cls, v: str | Path) -> Path:
        p = Path(v) if isinstance(v, str) else v
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()

    @field_validator("staging_dir", mode="before")
    @classmethod
    def _resolve_staging(cls, v: str | Path | None) -> Path | None:
        if v in (None, "", "None"):
            return None
        p = Path(v) if isinstance(v, str) else v
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


class Settings(BaseSettings):
    """Agregateur de toutes les sous-configurations."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding=_ENV_ENCODING,
        extra="ignore",
    )

    app_env: AppEnv = Field(default=AppEnv.dev, alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_dir: Path = Field(default=PROJECT_ROOT / "logs", alias="LOG_DIR")

    # Mode demonstration : active automatiquement sur Streamlit Community Cloud
    # (ou toute plateforme qui ne peut joindre ni PG Tailscale ni CH WSL2).
    # - Affiche un bandeau explicatif dans l'UI
    # - Desactive le bouton "Lancer la migration" (aucune ecriture possible)
    # - Les tests de connexion restent affiches mais echoueront reseau : c'est
    #   voulu, cela montre a l'utilisateur ou passent les flux reels.
    demo_mode: bool = Field(default=False, alias="DEMO_MODE")

    postgres: PostgresSettings = Field(default_factory=PostgresSettings)
    ssh: SshTunnelSettings = Field(default_factory=SshTunnelSettings)
    clickhouse: ClickHouseSettings = Field(default_factory=ClickHouseSettings)
    migration: MigrationSettings = Field(default_factory=MigrationSettings)

    @field_validator("log_dir", mode="before")
    @classmethod
    def _resolve_log_dir(cls, v: str | Path) -> Path:
        p = Path(v) if isinstance(v, str) else v
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()


settings = Settings()


def is_demo_mode() -> bool:
    """Retourne True si le mode demo est actif.

    Deux sources possibles, dans l'ordre :
      1. `st.secrets["app"]["demo_mode"]` (Streamlit Community Cloud ou autre
         plateforme qui remplit `.streamlit/secrets.toml`)
      2. variable d'env `DEMO_MODE` chargee par pydantic-settings depuis `.env`

    En local, on peut aussi forcer via `DEMO_MODE=true` dans `.env`.
    """
    # Source 1 : st.secrets (si streamlit est importe et configure)
    try:
        import streamlit as st  # import lazy pour que la lib soit utilisable hors Streamlit
        from_secrets = st.secrets.get("app", {}).get("demo_mode")
        if from_secrets is not None:
            return bool(from_secrets)
    except Exception:
        pass
    # Source 2 : env / .env
    return settings.demo_mode
