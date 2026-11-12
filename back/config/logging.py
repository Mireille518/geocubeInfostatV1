"""Logging structure avec structlog et masquage des secrets.

Les logs sont ecrits :
- en console (format colore en dev, JSON en prod) ;
- en fichier journalier avec rotation (logs/geocube-YYYYMMDD.log, JSON).

Un processor supprime automatiquement toute cle sensible (password, mdp,
token, secret, api_key) et masque les mots de passe inclus dans des URLs
de connexion.
"""
from __future__ import annotations

import logging
import logging.handlers
import re
import sys
from pathlib import Path
from typing import Any

import structlog
from structlog.types import EventDict, Processor

from config.settings import AppEnv, settings

_SENSITIVE_KEYS = {
    "password", "passwd", "pwd", "mdp", "secret", "token",
    "api_key", "apikey", "private_key", "private_key_passphrase",
    "authorization",
}

_URL_PASSWORD_RE = re.compile(
    r"(?P<scheme>[a-z][a-z0-9+.-]*://[^:/\s]+):(?P<pwd>[^@/\s]+)@",
    re.IGNORECASE,
)


def _mask_secrets(_: Any, __: str, event_dict: EventDict) -> EventDict:
    """Masque les valeurs sensibles dans l'event_dict et dans les URLs."""
    for key in list(event_dict.keys()):
        if key.lower() in _SENSITIVE_KEYS and event_dict[key]:
            event_dict[key] = "***"
    for key, value in list(event_dict.items()):
        if isinstance(value, str) and "://" in value:
            event_dict[key] = _URL_PASSWORD_RE.sub(r"\g<scheme>:***@", value)
    return event_dict


def _console_or_json() -> Processor:
    if settings.app_env == AppEnv.dev:
        return structlog.dev.ConsoleRenderer(colors=sys.stdout.isatty())
    return structlog.processors.JSONRenderer()


def setup_logging() -> None:
    """Configure structlog + logging stdlib. A appeler une fois au demarrage."""
    log_dir: Path = settings.log_dir
    log_dir.mkdir(parents=True, exist_ok=True)

    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    shared_processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _mask_secrets,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=shared_processors + [_console_or_json()],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    file_handler = logging.handlers.TimedRotatingFileHandler(
        log_dir / "geocube.log",
        when="midnight",
        backupCount=30,
        encoding="utf-8",
    )
    file_handler.setFormatter(
        logging.Formatter('{"time":"%(asctime)s","level":"%(levelname)s","msg":%(message)r}')
    )
    root.addHandler(file_handler)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Retourne un logger structlog pretele au module appelant."""
    return structlog.get_logger(name)
