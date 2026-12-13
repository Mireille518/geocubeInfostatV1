"""Non-regression : le .env avec BOM UTF-8 doit etre lu correctement.

Contexte : jusqu'au fix du 2026-12-14, pydantic-settings declarait
`env_file_encoding="utf-8"` sans `-sig`. Un fichier .env sauvegarde par
Notepad Windows commence souvent par les 3 bytes `\xef\xbb\xbf` (BOM UTF-8).
Avec `utf-8` strict, la premiere ligne est corrompue et pydantic-settings
abandonne silencieusement le fichier -> tous les settings retombent sur
leurs defauts hardcodes.

Ce bug a masque les vrais problemes de thread pendant plusieurs runs
(schema migration 5-13 echecs en cascade).
"""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def env_with_bom(tmp_path: Path, monkeypatch) -> Path:
    """Cree un .env commencant par un BOM UTF-8 + quelques cles."""
    content = "# commentaire\nPG_HOST=example.com\nPG_USER=alice\nPG_DATABASE=testdb\n"
    env_file = tmp_path / ".env"
    env_file.write_bytes(b"\xef\xbb\xbf" + content.encode("utf-8"))
    # Nettoie l'env pour forcer la lecture depuis le fichier
    for k in ("PG_HOST", "PG_USER", "PG_DATABASE", "PG_PORT"):
        monkeypatch.delenv(k, raising=False)
    return env_file


def test_env_file_with_bom_is_parsed(env_with_bom: Path) -> None:
    """Un .env avec BOM doit etre lu : -sig strip le BOM automatiquement."""
    from pydantic_settings import BaseSettings, SettingsConfigDict

    class _TestSettings(BaseSettings):
        model_config = SettingsConfigDict(
            env_file=env_with_bom,
            env_file_encoding="utf-8-sig",
            env_prefix="PG_",
            extra="ignore",
        )
        host: str = ""
        user: str = ""
        database: str = ""

    cfg = _TestSettings()
    assert cfg.host == "example.com", (
        "BOM casse la lecture : PG_HOST devrait etre lu malgre le BOM"
    )
    assert cfg.user == "alice"
    assert cfg.database == "testdb"


def test_env_file_without_bom_still_works(tmp_path: Path, monkeypatch) -> None:
    """Sanity : un .env sans BOM reste lu normalement avec utf-8-sig."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "PG_HOST=plain.example.com\nPG_USER=bob\nPG_DATABASE=plaindb\n",
        encoding="utf-8",
    )
    for k in ("PG_HOST", "PG_USER", "PG_DATABASE"):
        monkeypatch.delenv(k, raising=False)

    from pydantic_settings import BaseSettings, SettingsConfigDict

    class _TestSettings(BaseSettings):
        model_config = SettingsConfigDict(
            env_file=env_file,
            env_file_encoding="utf-8-sig",
            env_prefix="PG_",
            extra="ignore",
        )
        host: str = ""
        user: str = ""
        database: str = ""

    cfg = _TestSettings()
    assert cfg.host == "plain.example.com"
    assert cfg.user == "bob"
    assert cfg.database == "plaindb"


def test_project_settings_declare_utf8_sig() -> None:
    """Les settings de production doivent declarer utf-8-sig, pas utf-8 strict.

    Garde-fou : si quelqu'un revert ce fix ou rajoute un nouveau BaseSettings
    sans copier le bon encoding, ce test echoue.
    """
    # Note : `config.settings` est aussi le nom d'une variable dans config/__init__.py
    # (l'instance de Settings), donc on charge le sous-module via importlib
    # pour acceder aux CLASSES et pas a l'instance.
    import importlib
    settings_module = importlib.import_module("config.settings")

    for name in ("PostgresSettings", "ClickHouseSettings",
                 "SshTunnelSettings", "MigrationSettings", "Settings"):
        cls = getattr(settings_module, name)
        cfg = cls.model_config
        enc = cfg.get("env_file_encoding")
        assert enc == "utf-8-sig", (
            f"{name}.model_config.env_file_encoding = {enc!r}, attendu 'utf-8-sig' "
            "(resilience aux .env avec BOM)"
        )
