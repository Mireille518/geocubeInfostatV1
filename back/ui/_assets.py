"""Helpers partages entre les pages Streamlit (icones, en-tetes)."""
from __future__ import annotations

from pathlib import Path

import streamlit as st

# Repertoire racine des icones PNG (back/assets/icons/).
ICONS_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons"


def page_header(icon_file: str, title: str, alt: str | None = None) -> None:
    """Affiche l'icone PNG de la page suivie du titre, alignes.

    - icon_file : nom du fichier dans back/assets/icons/ (ex. "dashboard.png").
    - title    : titre humain, passe a st.title.
    - alt      : texte alternatif pour l'icone (accessibilite). Par defaut : title.
    """
    with st.container(horizontal=True, vertical_alignment="center"):
        st.image(
            str(ICONS_DIR / icon_file),
            width=72,
            alt=alt or title,
        )
        st.title(title)
