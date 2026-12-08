"""Page Connexions : tester PostgreSQL/GeoCube et ClickHouse.

Les champs du formulaire sont pre-remplis depuis .env mais peuvent etre
modifies en session pour un test ponctuel. Les mots de passe ne sont
jamais affiches ni logges.
"""
from __future__ import annotations

import streamlit as st

from config.logging import get_logger
from config.settings import ClickHouseMode, ClickHouseSettings, PostgresSettings, settings
from core.clickhouse_connector import make_client
from core.diagnostics import classify
from core.postgres_connector import PostgresConnector
from ui._assets import page_header

logger = get_logger(__name__)


def _pg_form() -> PostgresSettings:
    pg = settings.postgres
    with st.form("form_pg"):
        c1, c2 = st.columns([3, 1])
        host = c1.text_input("Hote PostgreSQL", value=pg.host, placeholder="ex. db.exemple.fr")
        port = c2.number_input("Port", value=pg.port, min_value=1, max_value=65535, step=1)

        c3, c4 = st.columns(2)
        database = c3.text_input("Base", value=pg.database)
        schema_name = c4.text_input("Schema a explorer", value=pg.schema_name)

        c5, c6 = st.columns(2)
        user = c5.text_input("Utilisateur", value=pg.user)
        pwd_default = pg.password.get_secret_value()
        password = c6.text_input("Mot de passe", value=pwd_default, type="password")

        submitted = st.form_submit_button("Tester la connexion PostgreSQL", type="primary")

    if submitted:
        from pydantic import SecretStr

        # On reconstruit un PostgresSettings override sans toucher au .env.
        override = pg.model_copy(
            update={
                "host": host.strip(),
                "port": int(port),
                "database": database.strip(),
                "schema_name": schema_name.strip() or "public",
                "user": user.strip(),
                "password": SecretStr(password),
            }
        )
        st.session_state["_pg_override"] = override
        _run_pg_test(override)
    return pg


def _run_pg_test(cfg: PostgresSettings) -> None:
    with st.spinner("Test de la connexion PostgreSQL..."):
        connector = PostgresConnector(cfg)
        status = connector.test_connection()

    if status.ok:
        st.success(f"Connecte : {status.server_version}")
        c1, c2, c3 = st.columns(3)
        c1.metric("Base", status.current_database or "—")
        c2.metric("Utilisateur", status.current_user or "—")
        c3.metric("Schemas accessibles", status.schemas_count)
        if status.has_postgis:
            st.info(f"PostGIS disponible : version {status.postgis_version}")
        else:
            st.warning(
                "PostGIS n'est pas installe sur cette base. "
                "La migration des donnees geospatiales ne sera pas possible."
            )
        logger.info(
            "pg_test_ok",
            host=cfg.host,
            port=cfg.port,
            database=cfg.database,
            postgis=status.has_postgis,
        )
    else:
        diag = classify(status.message)
        st.error(f"{diag.user_message} (categorie : {diag.category.value})")
        st.caption(f":material/lightbulb: {diag.hint}")
        with st.expander("Message technique", expanded=False):
            st.code(diag.technical)
        logger.warning(
            "pg_test_ko",
            host=cfg.host, port=cfg.port, database=cfg.database,
            category=diag.category.value,
        )


def _ch_form() -> None:
    ch = settings.clickhouse
    with st.form("form_ch"):
        mode = st.radio(
            "Mode",
            options=[ClickHouseMode.dryrun.value, ClickHouseMode.http.value],
            index=0 if ch.mode == ClickHouseMode.dryrun else 1,
            horizontal=True,
            help="DryRun simule les requetes tant qu'aucune instance n'est disponible.",
        )

        c1, c2 = st.columns([3, 1])
        host = c1.text_input("Hote ClickHouse", value=ch.host)
        port = c2.number_input(
            "Port", value=ch.port, min_value=1, max_value=65535, step=1
        )

        c3, c4 = st.columns(2)
        database = c3.text_input("Base", value=ch.database)
        secure = c4.checkbox("HTTPS", value=ch.secure)

        c5, c6 = st.columns(2)
        user = c5.text_input("Utilisateur", value=ch.user)
        pwd_default = ch.password.get_secret_value()
        password = c6.text_input("Mot de passe", value=pwd_default, type="password")

        submitted = st.form_submit_button("Tester la connexion ClickHouse", type="primary")

    if submitted:
        from pydantic import SecretStr

        override = ch.model_copy(
            update={
                "mode": ClickHouseMode(mode),
                "host": host.strip(),
                "port": int(port),
                "database": database.strip(),
                "secure": bool(secure),
                "user": user.strip(),
                "password": SecretStr(password),
            }
        )
        _run_ch_test(override)


def _run_ch_test(cfg: ClickHouseSettings) -> None:
    with st.spinner("Test de la connexion ClickHouse..."):
        client = make_client(cfg)
        status = client.test_connection()

    if status.ok:
        if status.mode == "dryrun":
            st.info(status.message)
        else:
            st.success(f"Connecte : ClickHouse {status.server_version}")
        c1, c2 = st.columns(2)
        c1.metric("Base courante", status.current_database or "—")
        c2.metric("Bases visibles", len(status.databases))
        if status.databases:
            st.write("Bases :", ", ".join(status.databases))
        logger.info("ch_test_ok", mode=status.mode, host=cfg.host, port=cfg.port)
    else:
        diag = classify(status.message)
        st.error(f"{diag.user_message} (categorie : {diag.category.value})")
        st.caption(f":material/lightbulb: {diag.hint}")
        with st.expander("Message technique", expanded=False):
            st.code(diag.technical)
        logger.warning(
            "ch_test_ko", host=cfg.host, port=cfg.port,
            category=diag.category.value,
        )


def render() -> None:
    page_header("connexion.png", "Connexions aux bases de donnees", alt="Icone connexions aux bases")
    st.caption(
        "Configurer et tester la source PostgreSQL/PostGIS (GeoCube) et "
        "la cible ClickHouse. Les mots de passe ne sont jamais logges."
    )

    tab_pg, tab_ch = st.tabs(["PostgreSQL / PostGIS (source)", "ClickHouse (cible)"])

    with tab_pg:
        st.subheader("Source GeoCube")
        st.caption("Connexion en lecture seule stricte. Aucune ecriture n'est permise.")
        _pg_form()

    with tab_ch:
        st.subheader("Cible ClickHouse")
        st.caption(
            "Le mode **DryRun** permet de developper sans instance reelle : "
            "les requetes sont journalisees dans les logs."
        )
        _ch_form()
