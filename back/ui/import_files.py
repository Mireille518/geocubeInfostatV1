"""Page Streamlit « Import de fichiers ».

Permet d'uploader un fichier CSV / JSON / JSONL / XLSX / XLS et de
l'importer dans une table ClickHouse (nouvelle ou existante), par chunks,
avec barre de progression et rapport d'import telechargeable.

Garde-fous :
- Idempotence : empeche d'importer deux fois le meme fichier vers la
  meme cible (UNIQUE sha256+db+table dans import_runs)
- Chunking : lecture streaming pour ne pas saturer la RAM
- Mode demo : bouton d'import desactive, affiche un bandeau
- Secrets : pas de logging du contenu des lignes
"""
from __future__ import annotations

import io
import time
from dataclasses import asdict

import pandas as pd
import streamlit as st

from config.logging import get_logger
from config.settings import is_demo_mode, settings
from core.clickhouse_connector import make_client
from core.file_importer import BadLineStrategy, CSVImporter, make_importer
from core.loader import ClickHouseLoader, infer_ch_schema
from metadata.sync_state import RunStatus, SyncStateStore
from ui._assets import page_header

logger = get_logger(__name__)

CHUNK_SIZE_DEFAULT = 10_000
CHUNK_SIZE_MIN = 500
CHUNK_SIZE_MAX = 100_000


def _store() -> SyncStateStore:
    return SyncStateStore(settings.migration.state_db_path)


def render() -> None:
    page_header("tableaudebord.png", "Import de fichiers vers ClickHouse",
                alt="Icone import de fichiers")
    st.caption(
        "Televerser un CSV / JSON / JSONL / XLSX / XLS et l'inserer dans une "
        "table ClickHouse par lots. Les fichiers sont lus en streaming."
    )

    if is_demo_mode():
        st.info(
            "Mode demonstration actif : l'import reel est desactive. "
            "Vous pouvez neanmoins televerser un fichier pour voir l'apercu "
            "et l'inference de schema.",
            icon=":material/visibility:",
        )

    tabs = st.tabs(["Nouvel import", "Historique"])
    with tabs[0]:
        _tab_new_import()
    with tabs[1]:
        _tab_history()


# ---------- onglet Nouvel import ----------

def _tab_new_import() -> None:
    uploaded = st.file_uploader(
        "Fichier a importer",
        type=["csv", "tsv", "json", "jsonl", "ndjson", "xlsx", "xls"],
        accept_multiple_files=False,
        help=(
            "Formats pris en charge. Taille max par defaut : 200 MB "
            "(modifiable via Streamlit maxUploadSize). Pour > 1 Go, "
            "privilegier JSONL (streaming vrai)."
        ),
    )
    if uploaded is None:
        return

    data = uploaded.getvalue()
    filename = uploaded.name

    # Pour CSV, on expose des controles : separateur, encodage, strategie
    is_csv = filename.lower().endswith((".csv", ".tsv", ".txt"))
    sep_override = None
    enc_override = None
    bad_strategy = BadLineStrategy.error

    if is_csv:
        with st.expander("Options CSV", expanded=False):
            cA, cB, cC = st.columns(3)
            sep_choice = cA.selectbox(
                "Separateur",
                options=["Detecter (auto)", "Virgule ,", "Point-virgule ;",
                         "Tabulation", "Pipe |", "Autre..."],
                index=0,
            )
            custom_sep = cA.text_input("Separateur personnalise",
                                       value="", max_chars=3,
                                       disabled=sep_choice != "Autre...")
            enc_choice = cB.selectbox(
                "Encodage",
                options=["Detecter (auto)", "utf-8", "utf-8-sig", "cp1252", "latin-1"],
                index=0,
            )
            bad_choice = cC.selectbox(
                "Lignes malformees",
                options=[
                    "Arreter (strict)",
                    "Ignorer avec rapport",
                    "Mettre de cote (quarantaine)",
                ],
                index=0,
                help="Aucune ligne n'est jamais supprimee silencieusement.",
            )
            sep_override = {
                "Virgule ,": ",", "Point-virgule ;": ";",
                "Tabulation": "\t", "Pipe |": "|",
                "Autre...": custom_sep or None,
            }.get(sep_choice)
            enc_override = None if enc_choice.startswith("Detecter") else enc_choice
            bad_strategy = {
                "Arreter (strict)": BadLineStrategy.error,
                "Ignorer avec rapport": BadLineStrategy.skip,
                "Mettre de cote (quarantaine)": BadLineStrategy.quarantine,
            }[bad_choice]

    try:
        if is_csv:
            importer = CSVImporter(
                data, filename,
                sep=sep_override, encoding=enc_override,
                bad_lines_strategy=bad_strategy,
            )
            st.caption(
                f"Dialecte : sep={importer.dialect.sep!r} "
                f"encoding={importer.dialect.encoding} "
                f"detecte={importer.dialect.detected}"
            )
        else:
            importer = make_importer(filename, data)
    except NotImplementedError as exc:
        st.error(str(exc), icon=":material/block:")
        return
    except ValueError as exc:
        st.error(str(exc), icon=":material/block:")
        return

    meta = importer.file_meta()

    cols = st.columns(4)
    cols[0].metric("Nom", meta.filename)
    cols[1].metric("Format", meta.format)
    cols[2].metric("Taille", _fmt_bytes(meta.bytes_total))
    cols[3].metric("Empreinte", meta.sha256_prefix[:12] + "...")

    with st.expander("Apercu (100 premieres lignes)", expanded=True):
        try:
            preview = importer.preview(n_rows=100)
            st.dataframe(preview, hide_index=True, width="stretch")
            st.caption(
                f"Colonnes detectees : {len(preview.columns)} "
                f"({', '.join(preview.columns[:10])}"
                f"{'...' if len(preview.columns) > 10 else ''})"
            )
        except Exception as exc:
            st.error(f"Lecture de l'apercu echouee : {exc}", icon=":material/error:")
            return

    # --- Parametres de destination ---
    st.subheader("Destination ClickHouse")
    c1, c2 = st.columns(2)
    ch_database = c1.text_input(
        "Base", value=settings.clickhouse.database,
        help="Base de destination. Sera creee si elle n'existe pas.",
    )
    default_table = filename.rsplit(".", 1)[0].lower().replace("-", "_").replace(" ", "_")
    ch_table = c2.text_input(
        "Table", value=default_table,
        help="Nom de la table cible. Sera creee si elle n'existe pas (MergeTree).",
    )

    c3, c4 = st.columns(2)
    chunk_size = c3.number_input(
        "Taille des lots (chunk_size)",
        min_value=CHUNK_SIZE_MIN, max_value=CHUNK_SIZE_MAX,
        value=CHUNK_SIZE_DEFAULT, step=500,
        help="Nombre de lignes par INSERT ClickHouse. Plus eleve = plus rapide, plus de RAM.",
    )
    create_auto = c4.toggle(
        "Creer la table si elle n'existe pas",
        value=True,
        help="Infere les types CH a partir des dtypes pandas, puis "
             "CREATE TABLE IF NOT EXISTS. Sinon, l'import echoue si la table "
             "n'existe pas.",
    )

    # --- Apercu DDL si create_auto active ---
    if create_auto:
        try:
            preview_df = importer.preview(n_rows=500)
            schema = infer_ch_schema(preview_df)
        except Exception as exc:
            schema = []
            st.warning(f"Inference des types echouee : {exc}", icon=":material/warning:")
        if schema:
            with st.expander(
                f"Apercu du schema ClickHouse propose ({len(schema)} colonnes)",
                expanded=False,
            ):
                st.dataframe(
                    pd.DataFrame(schema, columns=["Colonne (CH)", "Type ClickHouse"]),
                    hide_index=True, width="stretch",
                )
                st.caption(
                    "Les colonnes sont sanitisees (accents retires, espaces -> _) "
                    "et toutes Nullable pour tolerer les valeurs manquantes."
                )

    # --- Idempotence : avertissement si deja importe ---
    store = _store()
    prev = store.find_import(meta.sha256_prefix, ch_database.strip(), ch_table.strip())
    if prev is not None:
        st.warning(
            f"Ce fichier a deja ete importe vers `{ch_database}.{ch_table}` "
            f"le {prev.started_at} (import #{prev.id}, statut : {prev.status.value}, "
            f"{prev.rows_inserted} lignes). Pour forcer un nouvel import, "
            f"changer de table cible ou supprimer l'entree dans "
            f"`metadata/migration.db` table `import_runs`.",
            icon=":material/history:",
        )

    # --- Lancement ---
    demo = is_demo_mode()
    if st.button(
        "Lancer l'import",
        type="primary",
        disabled=demo or (prev is not None),
        help=("Desactive en mode demo." if demo else
              "Deja importe." if prev is not None else None),
    ):
        _execute_import(
            importer, meta, chunk_size=int(chunk_size),
            ch_database=ch_database.strip(), ch_table=ch_table.strip(),
            create_auto=create_auto,
        )


# ---------- erreur typee ----------

class _InfraError(Exception):
    """Erreur d'infrastructure (table absente, auth, reseau).

    Doit interrompre l'import immediatement sans compter les lignes comme
    rejetees : la cause n'est pas la donnee mais l'infra.
    """


_INFRA_MARKERS = (
    "unknown_table", "does not exist",       # UNKNOWN_TABLE
    "connection refused", "connection reset",
    "timeout", "timed out",
    "authentication failed", "code: 516",
    "unknown_database",
    "no route to host",
)


def _classify_insert_error(exc: BaseException) -> str:
    """Classe une exception de insert_df :
       - 'infra'   -> interrompt tout l'import (UNKNOWN_TABLE / auth / reseau)
       - 'data'    -> ligne / batch rejete, on continue
    """
    msg = str(exc).lower()
    if any(m in msg for m in _INFRA_MARKERS):
        return "infra"
    return "data"


def _execute_import(
    importer, meta, *, chunk_size: int, ch_database: str, ch_table: str,
    create_auto: bool,
) -> None:
    store = _store()
    ch = make_client(settings.clickhouse)
    loader = ClickHouseLoader(ch)

    # Historique
    run = store.start_import(
        filename=meta.filename,
        file_sha256=meta.sha256_prefix,
        fmt=meta.format,
        ch_database=ch_database,
        ch_table=ch_table,
        bytes_total=meta.bytes_total,
    )

    progress = st.progress(0, text="Import en cours...")
    status_box = st.empty()
    rows_box = st.empty()

    try:
        loader.ensure_database(ch_database)
    except Exception as exc:
        # Impossible de creer la base -> infra, 0 rejete
        msg = f"Impossible d'acceder a ClickHouse : {str(exc)[:300]}"
        logger.error("import_infra_fail_ensure_db", run_id=run.id, error=msg)
        store.finish_import(run.id, RunStatus.failed, error=msg)
        status_box.error(msg, icon=":material/error:")
        return

    # --- create_auto : on cree la table a partir du 1er chunk ---
    table_exists = loader.table_exists(ch_database, ch_table)

    if not table_exists and not create_auto:
        msg = (
            f"La table `{ch_database}.{ch_table}` n'existe pas. "
            "Activez « Creer la table si elle n'existe pas » ou creez-la "
            "manuellement avant l'import."
        )
        logger.error("import_infra_fail_table_missing", run_id=run.id, error=msg)
        store.finish_import(run.id, RunStatus.failed, error=msg)
        status_box.error(msg, icon=":material/block:")
        return

    total_rows = 0
    total_batches = 0
    rejected = 0
    rows_target_approx = max(meta.bytes_total // 200, 1) if meta.bytes_total > 0 else 1
    start = time.monotonic()
    first_chunk_handled = False
    first_error: str | None = None

    try:
        for chunk in importer.iter_chunks(chunk_size):
            # Create auto au tout premier chunk (si pas encore existante)
            if not first_chunk_handled and create_auto and not table_exists:
                try:
                    loader.create_table_from_dataframe(
                        ch_database, ch_table, chunk.rows,
                    )
                    logger.info(
                        "import_create_table_auto",
                        database=ch_database, table=ch_table,
                        n_columns=len(chunk.rows.columns),
                    )
                except Exception as exc:
                    msg = f"Creation de la table echouee : {str(exc)[:300]}"
                    logger.error("import_create_table_failed",
                                 run_id=run.id, error=msg)
                    store.finish_import(run.id, RunStatus.failed, error=msg)
                    status_box.error(msg, icon=":material/error:")
                    return
            first_chunk_handled = True

            try:
                loader.insert_from_dataframe(ch_database, ch_table, chunk.rows)
                total_rows += len(chunk.rows)
                total_batches += 1
            except Exception as exc:
                category = _classify_insert_error(exc)
                err_text = str(exc)[:300]
                logger.warning(
                    "import_chunk_insert_failed",
                    batch=chunk.index, rows=len(chunk.rows),
                    category=category, error=err_text,
                )
                if category == "infra":
                    # Interruption immediate, 0 ligne compte comme rejetee
                    msg = f"Erreur d'infrastructure : {err_text}"
                    store.finish_import(run.id, RunStatus.failed, error=msg)
                    status_box.error(msg, icon=":material/error:")
                    return
                # Erreur donnees : chunk rejete, on continue
                rejected += len(chunk.rows)
                if first_error is None:
                    first_error = err_text

            # Mise a jour compteurs + UI
            store.update_import_counters(
                run.id, rows_total=total_rows + rejected,
                rows_inserted=total_rows, rows_rejected=rejected,
            )
            pct = min(1.0, total_rows / max(1, rows_target_approx))
            progress.progress(pct, text=f"{total_batches} lot(s) traite(s)")
            rows_box.info(
                f"{total_rows:_} ligne(s) inseree(s), {rejected:_} rejetee(s), "
                f"dernier lot = {len(chunk.rows):_} lignes"
                .replace("_", " ")
            )

        duration = time.monotonic() - start
        store.update_import_counters(
            run.id, rows_total=total_rows + rejected,
            rows_inserted=total_rows, rows_rejected=rejected,
        )

        # --- Determination du statut final ---
        if total_rows == 0 and rejected > 0:
            # Toutes les lignes rejetees mais pas d'erreur infra
            status = RunStatus.failed
            msg = f"0 ligne inseree, {rejected} rejetees. 1re erreur : {first_error or '?'}"
            store.finish_import(run.id, status, error=msg)
            status_box.error(msg, icon=":material/error:")
        elif rejected > 0:
            status = RunStatus.completed_with_errors
            msg = (
                f"{total_rows:_} inserees, {rejected:_} rejetees "
                f"({100*total_rows/(total_rows+rejected):.1f}% succes). "
                f"1re erreur : {first_error or '?'}"
            ).replace("_", " ")
            store.finish_import(run.id, status, error=msg)
            status_box.warning(msg, icon=":material/warning:")
        elif total_rows == 0:
            status = RunStatus.failed
            msg = "0 ligne lue dans le fichier (fichier vide ou erreur de parsing)."
            store.finish_import(run.id, status, error=msg)
            status_box.error(msg, icon=":material/error:")
        else:
            status = RunStatus.completed
            store.finish_import(run.id, status)
            status_box.success(
                f"Import termine : {total_rows:_} lignes en {total_batches} lot(s) "
                f"({duration:.1f} s)".replace("_", " "),
                icon=":material/check_circle:",
            )

    except Exception as exc:
        logger.exception("import_failed", run_id=run.id)
        store.finish_import(run.id, RunStatus.failed, error=str(exc)[:500])
        status_box.error(f"Import echoue : {exc}", icon=":material/error:")

    st.caption(f"Import #{run.id} - voir l'onglet Historique pour le detail.")


# ---------- onglet Historique ----------

def _tab_history() -> None:
    store = _store()
    runs = store.list_imports(limit=100)
    if not runs:
        st.info("Aucun import enregistre pour le moment.")
        return

    df = pd.DataFrame([
        {
            "id": r.id,
            "Fichier": r.filename,
            "Format": r.format,
            "Taille": _fmt_bytes(r.bytes_total or 0),
            "Cible": f"{r.ch_database}.{r.ch_table}",
            "Lignes": r.rows_inserted,
            "Rejetees": r.rows_rejected,
            "Statut": r.status.value,
            "Debut": r.started_at,
            "Fin": r.finished_at or "",
        }
        for r in runs
    ])
    st.dataframe(df, hide_index=True, width="stretch")

    st.download_button(
        label=":material/download: Exporter l'historique (CSV)",
        data=df.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig"),
        file_name="geocube_imports_history.csv",
        mime="text/csv",
        key="import_history_export",
    )


def _fmt_bytes(n: int) -> str:
    for unit in ["o", "Kio", "Mio", "Gio", "Tio"]:
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "o" else f"{n} o"
        n = n / 1024
    return f"{n:.1f} Pio"
