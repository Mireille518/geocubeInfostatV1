"""Point d'entree Streamlit.

Lance avec :
    streamlit run app.py

Initialise le logging une seule fois puis declare la navigation multipage
via st.navigation / st.Page (Streamlit >= 1.36).
"""
from __future__ import annotations

import streamlit as st

from config.logging import get_logger, setup_logging

setup_logging()
logger = get_logger("app")


def main() -> None:
    st.set_page_config(
        page_title="GeoCube Migration",
        page_icon="🗂️",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    from ui import connexions, dashboard, explorateur

    pages = [
        st.Page(dashboard.render, title="Tableau de bord", icon="📊", default=True),
        st.Page(connexions.render, title="Connexions", icon="🔌"),
        st.Page(explorateur.render, title="Explorateur", icon="🗂️"),
    ]
    nav = st.navigation(pages)
    nav.run()


if __name__ == "__main__":
    main()
