"""Tests du module core.diagnostics (classification d'erreurs)."""
from __future__ import annotations

import pytest

from core.diagnostics import ErrorCategory, classify


@pytest.mark.parametrize("msg, expected", [
    ("Echec : Connection refused (host unreachable)", ErrorCategory.reseau),
    ("could not translate host name 'bad.host'", ErrorCategory.reseau),
    ("timeout expired", ErrorCategory.reseau),
    ("password authentication failed for user postgres", ErrorCategory.authentification),
    ("Code: 516. Authentication failed", ErrorCategory.authentification),
    ("permission denied for table valeurs_vinit_iris", ErrorCategory.permissions),
    ("Code: 497. ACCESS_DENIED", ErrorCategory.permissions),
    ("Configuration PG incomplete : PG_HOST vide", ErrorCategory.configuration),
    ("Database geocube does not exist", ErrorCategory.configuration),
    ("Code: 81. UNKNOWN_DATABASE", ErrorCategory.configuration),
    ("Quelque chose d'absolument imprevisible", ErrorCategory.inconnue),
])
def test_classify_known_messages(msg: str, expected: ErrorCategory):
    diag = classify(msg)
    assert diag.category == expected
    assert diag.user_message
    assert diag.hint
    assert diag.technical == msg[:500]


def test_classify_none_is_inconnue():
    diag = classify(None)
    assert diag.category == ErrorCategory.inconnue


def test_classify_truncates_long_messages():
    long_msg = "x" * 1000
    diag = classify(long_msg)
    assert len(diag.technical) == 500


def test_classify_never_leaks_credential_words():
    """Les messages conseil / user ne doivent jamais contenir des mots sensibles."""
    diag = classify("password authentication failed for secret123 user")
    # Le hint ne cite pas la valeur du mot de passe
    assert "secret123" not in diag.hint
    assert "secret123" not in diag.user_message
