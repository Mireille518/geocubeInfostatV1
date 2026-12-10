"""Point d'entree Streamlit.

Lance avec :
    streamlit run app.py

Initialise le logging une seule fois puis declare la navigation multipage
via st.navigation / st.Page (Streamlit >= 1.36).

Auth OIDC (optionnelle) :
- Si `.streamlit/secrets.toml` contient une section [auth] avec un client_id,
  l'app exige un login via un provider OIDC (GitLab geomadagascar.org en
  production) et filtre eventuellement sur les groupes GitLab.
- Si aucun [auth] n'est configure, l'app fonctionne comme avant (mode
  dev local), avec un bandeau d'avertissement dans la sidebar.
"""
from __future__ import annotations

import streamlit as st

from config.logging import get_logger, setup_logging
from config.settings import is_demo_mode

setup_logging()
logger = get_logger("app")


def _demo_banner() -> None:
    """Bandeau affiche en haut de chaque page quand DEMO_MODE est actif.

    Previent l'utilisateur que les connexions reelles (PG via Tailscale,
    CH WSL2) ne sont pas joignables depuis cette plateforme. Le bouton
    'Lancer la migration' est desactive cote page Migration.
    """
    if not is_demo_mode():
        return
    st.warning(
        "Vous consultez une **demonstration** de GeoCube Migration. "
        "Les connexions PostgreSQL (via Tailscale) et ClickHouse (WSL2) ne sont "
        "pas joignables depuis cette plateforme d'hebergement. L'interface est "
        "pleinement navigable mais aucune migration reelle ne peut etre lancee.",
        icon=":material/visibility:",
    )


def _auth_configured() -> bool:
    """Retourne True si [auth] contient un client_id non vide dans secrets.toml."""
    try:
        return bool(st.secrets.get("auth", {}).get("client_id"))
    except Exception:
        return False


def _enforce_auth() -> None:
    """Applique l'auth OIDC si configuree, sinon mode dev local.

    - Non configure : bandeau d'avertissement, acces libre (localhost uniquement attendu).
    - Configure + non connecte : page de login, st.stop().
    - Configure + connecte hors groupe : erreur d'autorisation + bouton deconnexion.
    - Configure + connecte autorise : badge utilisateur + bouton deconnexion en sidebar.
    """
    if not _auth_configured():
        st.sidebar.warning(
            "Auth OIDC non configuree. Mode dev local : ne pas exposer cette "
            "instance publiquement sans configurer `.streamlit/secrets.toml`.",
            icon=":material/lock_open:",
        )
        return

    if not st.user.is_logged_in:
        st.title("GeoCube Migration")
        st.write("Connexion requise.")
        if st.button("Se connecter avec GitLab", type="primary"):
            st.login()
        st.stop()

    # Filtrage par groupe GitLab (claim `groups_direct` ou `groups`).
    allowed_groups = list(st.secrets.get("auth", {}).get("allowed_groups", []))
    if allowed_groups:
        user_groups = (
            getattr(st.user, "groups_direct", None)
            or getattr(st.user, "groups", None)
            or []
        )
        if not set(allowed_groups) & set(user_groups):
            st.error(
                "Acces refuse : votre compte GitLab n'appartient a aucun des "
                f"groupes autorises ({', '.join(allowed_groups)}).",
                icon=":material/block:",
            )
            logger.warning(
                "auth_denied_group",
                email=getattr(st.user, "email", None),
                groups=user_groups,
            )
            if st.button("Se deconnecter"):
                st.logout()
            st.stop()

    # Utilisateur authentifie et autorise : afficher identite + bouton deconnexion.
    with st.sidebar:
        st.caption(f":material/account_circle: {st.user.name or st.user.email}")
        if st.button("Se deconnecter", key="_logout_btn", width="stretch"):
            st.logout()


def main() -> None:
    st.set_page_config(
        page_title="GeoCube Migration",
        page_icon="🗂️",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    _enforce_auth()
    _demo_banner()

    from ui import (
        connexions, dashboard, explorateur, import_files,
        migration, schema_migration, sync,
    )

    # IMPORTANT : chaque st.Page a besoin d'un url_path unique.
    # Sans ce parametre, Streamlit utilise le __name__ de la callable
    # (toutes nos pages exposent `render`), ce qui genere un conflit
    # "Two pages resolve to the URL pathname /render".
    # Icones : famille Material unifiee (coherence pro, pas d'emoji).
    pages = [
        st.Page(
            dashboard.render,
            title="Tableau de bord",
            icon=":material/dashboard:",
            url_path="dashboard",
            default=True,
        ),
        st.Page(
            connexions.render,
            title="Connexions",
            icon=":material/database:",
            url_path="connexions",
        ),
        st.Page(
            explorateur.render,
            title="Explorateur",
            icon=":material/folder_open:",
            url_path="explorateur",
        ),
        st.Page(
            migration.render,
            title="Migration table",
            icon=":material/moving:",
            url_path="migration",
        ),
        st.Page(
            schema_migration.render,
            title="Migration schema",
            icon=":material/account_tree:",
            url_path="schema_migration",
        ),
        st.Page(
            import_files.render,
            title="Import fichiers",
            icon=":material/upload_file:",
            url_path="import",
        ),
        st.Page(
            sync.render,
            title="Surveillance",
            icon=":material/sync:",
            url_path="surveillance",
        ),
    ]
    nav = st.navigation(pages)
    nav.run()


if __name__ == "__main__":
    main()
