"""Helpers visuels partages entre les pages Streamlit.

Expose :
- page_header(icon_file, title, alt) : injection CSS + icone + titre
- status_badge(label, kind) : pill colore unifie (statuts d'execution)
- stat_card(label, value, hint) : carte de stat sobre (alternative a st.metric)
- section_header(title, subtitle) : titre de section avec sous-titre discret

Conventions :
- Toujours appeler page_header en premier dans render() : injecte le CSS.
- Les composants custom utilisent les classes `gc-*` definies dans _style.py.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import streamlit as st

from ui._style import inject_global_css

ICONS_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons"


BadgeKind = Literal[
    "success", "warning", "error", "info", "neutral", "running",
]

# Mapping canonique statut interne -> (kind visuel, libelle francais).
# Centralise ici pour que toutes les pages affichent les memes etats.
_STATUS_MAP: dict[str, tuple[BadgeKind, str]] = {
    # Schema migration runs
    "pending": ("neutral", "En attente"),
    "running": ("running", "En cours"),
    "completed": ("success", "Terminee"),
    "completed_with_errors": ("warning", "Terminee (avec erreurs)"),
    "ok": ("success", "Terminee"),           # legacy
    "failed": ("error", "Echec"),
    "cancelled": ("neutral", "Annulee"),
    "paused": ("warning", "En pause"),
    # Table / import runs
    "skipped": ("neutral", "Ignoree"),
    "interrupted": ("warning", "Interrompue"),
    "error": ("error", "Erreur"),
}


def page_header(icon_file: str, title: str, alt: str | None = None) -> None:
    """Affiche l'icone PNG (si disponible) suivie du titre de page.

    Injecte aussi le CSS global une fois par session.
    Si le PNG n'existe pas, on continue sans erreur : seul le titre s'affiche.
    """
    inject_global_css()
    icon_path = ICONS_DIR / icon_file
    with st.container(horizontal=True, vertical_alignment="center"):
        if icon_path.exists():
            st.image(str(icon_path), width=72, alt=alt or title)
        st.title(title)


def status_badge(status: str, *, text: str | None = None) -> None:
    """Affiche un badge pill pour un statut d'execution.

    `status` est la valeur canonique (ex. "running", "completed_with_errors").
    Si elle n'est pas dans la map, on affiche un badge neutre avec le libelle.
    `text` permet de forcer un libelle personnalise (ex. compteurs).
    """
    kind, default_label = _STATUS_MAP.get(status, ("neutral", status))
    label = text or default_label
    html = (
        f'<span class="gc-badge gc-badge--{kind}">'
        f'<span class="gc-badge__dot"></span>{_escape(label)}'
        f'</span>'
    )
    st.markdown(html, unsafe_allow_html=True)


def status_badge_html(status: str, *, text: str | None = None) -> str:
    """Retourne le HTML du badge (utile pour composer dans un markdown).

    Utile quand on veut inserer plusieurs badges sur une meme ligne via
    un `st.markdown` compose.
    """
    kind, default_label = _STATUS_MAP.get(status, ("neutral", status))
    label = text or default_label
    return (
        f'<span class="gc-badge gc-badge--{kind}">'
        f'<span class="gc-badge__dot"></span>{_escape(label)}'
        f'</span>'
    )


def stat_card(label: str, value: str, hint: str | None = None) -> None:
    """Carte de statistique sobre (alternative a st.metric).

    A utiliser quand on veut un rendu plus posey/lisible que les st.metric
    serres. Rendu via HTML pour un controle fin de la typographie.
    """
    hint_html = f'<div class="gc-card__hint">{_escape(hint)}</div>' if hint else ""
    html = (
        '<div class="gc-card">'
        f'<div class="gc-card__label">{_escape(label)}</div>'
        f'<div class="gc-card__value">{_escape(value)}</div>'
        f'{hint_html}'
        '</div>'
    )
    st.markdown(html, unsafe_allow_html=True)


def section_header(title: str, subtitle: str | None = None) -> None:
    """Titre de section avec sous-titre discret (optionnel).

    Utile pour structurer une page sans multiplier les `st.subheader`.
    """
    sub_html = (
        f'<div class="gc-section__subtitle">{_escape(subtitle)}</div>'
        if subtitle else ""
    )
    html = (
        '<div class="gc-section">'
        f'<div class="gc-section__title">{_escape(title)}</div>'
        f'{sub_html}'
        '</div>'
    )
    st.markdown(html, unsafe_allow_html=True)


def _escape(text: str) -> str:
    """Escape minimal pour injection HTML dans Streamlit markdown."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
