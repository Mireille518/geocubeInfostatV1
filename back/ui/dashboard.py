"""Page Dashboard (placeholder Phase 2)."""
from __future__ import annotations

import streamlit as st

from config.settings import settings
from ui._assets import page_header


def render() -> None:
    page_header("tableaudebord.png", "Tableau de bord GeoCube", alt="Icone tableau de bord")
    st.caption(
        "Vue d'ensemble de l'activite de migration. "
        "Les indicateurs seront alimentes a partir de la phase 5."
    )

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Tables decouvertes", "—")
    col2.metric("Tables migrees", "—")
    col3.metric("Lignes transferees", "—")
    col4.metric("Volume transfere", "—")

    st.divider()
    st.subheader("Etat courant")
    st.info(
        "Phase 2 — Initialisation en cours. "
        "Rendez-vous sur la page **Connexions** pour tester l'acces aux bases."
    )

    with st.expander("Environnement charge"):
        st.write(
            {
                "APP_ENV": settings.app_env.value,
                "LOG_LEVEL": settings.log_level,
                "LOG_DIR": str(settings.log_dir),
                "STATE_DB": str(settings.migration.state_db_path),
                "BATCH_SIZE_DEFAULT": settings.migration.batch_size_default,
                "CH_MODE": settings.clickhouse.mode.value,
            }
        )
