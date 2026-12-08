"""Diagnostic structure des erreurs de connexion PostgreSQL / ClickHouse.

Classe un message d'erreur brut (venant d'une exception connecteur) dans
l'une des 5 categories : CONFIGURATION, RESEAU, AUTHENTIFICATION,
PERMISSIONS, INCONNUE.

Aucune I/O reseau : on fait du pattern-matching sur les chaines. Permet
a l'UI d'orienter l'utilisateur vers le bon correctif sans lui faire lire
les tracebacks techniques.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ErrorCategory(str, Enum):
    configuration = "configuration"
    reseau = "reseau"
    authentification = "authentification"
    permissions = "permissions"
    inconnue = "inconnue"


@dataclass(frozen=True)
class Diagnostic:
    category: ErrorCategory
    user_message: str      # phrase courte pour l'UI
    hint: str              # piste d'action concrete
    technical: str         # message brut (log + expander)


# Motifs par categorie, dans l'ordre : le premier qui match gagne.
_PATTERNS: list[tuple[ErrorCategory, tuple[str, ...], str, str]] = [
    (
        ErrorCategory.configuration,
        ("Configuration", "pg_host", "PG_HOST", "incomplete", "vide",
         "is_configured"),
        "Configuration incomplete.",
        "Renseignez PG_HOST / PG_USER / PG_PASSWORD dans back/.env puis "
        "relancez l'application, ou utilisez le formulaire ci-dessous.",
    ),
    (
        ErrorCategory.reseau,
        ("timeout", "timed out", "could not translate", "could not connect",
         "Connection refused", "ECONNREFUSED", "host name", "No route to host",
         "Network is unreachable", "server closed the connection"),
        "Impossible de joindre le serveur.",
        "Verifiez que Tailscale est actif, que l'IP est correcte et que le "
        "port est ouvert (ex : `ping` / `tnc -Port 5432`).",
    ),
    (
        ErrorCategory.authentification,
        ("password authentication failed", "authentication failed",
         "no password supplied", "Code: 516", "Code: 192", "Code: 194",
         "role \"", "role does not exist"),
        "Authentification refusee.",
        "Verifiez le nom d'utilisateur et le mot de passe. Pour ClickHouse, "
        "l'utilisateur par defaut est `default`.",
    ),
    (
        ErrorCategory.permissions,
        ("permission denied", "must be owner", "insufficient privilege",
         "ACCESS_DENIED", "Code: 497"),
        "Permissions insuffisantes.",
        "Le compte utilise n'a pas les droits requis. Demandez a l'admin "
        "d'ajouter CONNECT + USAGE sur la base, ou SELECT sur les tables.",
    ),
    (
        ErrorCategory.configuration,
        ("Database", "does not exist", "UNKNOWN_DATABASE", "Code: 81",
         "database \"", "database geocube does not exist"),
        "La base indiquee n'existe pas.",
        "Verifiez le nom de la base (`CH_DATABASE` / `PG_DATABASE`) ou "
        "demandez a l'admin de la creer.",
    ),
]


def classify(message: str | None) -> Diagnostic:
    """Classe un message d'erreur brut et renvoie un Diagnostic."""
    raw = message or ""
    low = raw.lower()
    for category, needles, user_msg, hint in _PATTERNS:
        if any(n.lower() in low for n in needles):
            return Diagnostic(
                category=category,
                user_message=user_msg,
                hint=hint,
                technical=raw[:500],
            )
    return Diagnostic(
        category=ErrorCategory.inconnue,
        user_message="Erreur non categorisee.",
        hint=("Consultez le message technique dans l'expander. "
              "Si le probleme persiste, examinez logs/geocube.log."),
        technical=raw[:500],
    )
