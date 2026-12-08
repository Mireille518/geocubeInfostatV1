"""Importers de fichiers vers ClickHouse, en streaming (chunk par chunk).

Objectif : importer un fichier **sans jamais le charger entierement en RAM**.
Chaque importer expose `iter_chunks(chunk_size)` qui rend des DataFrames pandas
de taille bornee. Le ClickHouseLoader insere chaque chunk au fur et a mesure.

Formats :
- CSVImporter      : `pandas.read_csv(chunksize=)` sur un stream en lecture
- JSONImporter     : traite JSON tableau (pandas.read_json chunked indisponible,
                     on load prudemment en memoire puis on decoupe)
- JSONLImporter    : JSON Lines, strictement streaming via `iter_lines`
- ExcelImporter    : ajoute en Phase C

Chaque importer expose aussi :
- preview(n_rows) : apercu (ne consomme pas le stream reel)
- estimate_rows() : borne superieure (non bloquant sur gros fichier)
"""
from __future__ import annotations

import hashlib
import io
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Literal

import pandas as pd

from config.logging import get_logger

logger = get_logger(__name__)


# Taille max par defaut pour hasher le debut du fichier (10 MB).
# Suffisant pour distinguer deux fichiers sans scan complet d'un gros CSV.
HASH_PREFIX_BYTES = 10 * 1024 * 1024

SupportedFormat = Literal["csv", "json", "jsonl", "xlsx", "xls"]


@dataclass
class FileMeta:
    filename: str
    format: SupportedFormat
    bytes_total: int
    sha256_prefix: str      # SHA-256 des HASH_PREFIX_BYTES premiers octets + taille


@dataclass
class ImportChunk:
    """Un lot pret a etre insere dans ClickHouse."""
    index: int                # 0-indexed
    rows: pd.DataFrame
    bytes_read: int            # cumul (approximation sur CSV)


def compute_file_hash(source: bytes | io.BufferedIOBase, total_size: int) -> str:
    """Retourne un SHA-256 des `HASH_PREFIX_BYTES` premiers octets + total_size.

    Distingue deux fichiers sans parcourir tous les octets d'un fichier volumineux.
    Documente : collision possible si les premiers 10 MB ET la taille sont
    identiques, mais c'est hautement improbable sur des donnees reelles.
    """
    h = hashlib.sha256()
    if isinstance(source, (bytes, bytearray)):
        h.update(source[:HASH_PREFIX_BYTES])
    else:
        source.seek(0)
        remaining = HASH_PREFIX_BYTES
        while remaining > 0:
            chunk = source.read(min(remaining, 1024 * 1024))
            if not chunk:
                break
            h.update(chunk)
            remaining -= len(chunk)
        source.seek(0)
    # On ajoute aussi la taille pour reduire les faux positifs.
    h.update(str(total_size).encode("ascii"))
    return h.hexdigest()


class FileImporter(ABC):
    """Interface commune a tous les formats."""

    def __init__(self, source: bytes | Path | io.BufferedIOBase, filename: str) -> None:
        self._filename = filename
        self._source = source
        if isinstance(source, Path):
            self._bytes_total = source.stat().st_size
        elif isinstance(source, (bytes, bytearray)):
            self._bytes_total = len(source)
        else:
            # Flux upload Streamlit (BytesIO ou similaire) : connait sa taille via getvalue
            try:
                self._bytes_total = len(source.getvalue())  # type: ignore[attr-defined]
            except Exception:
                self._bytes_total = -1

    @property
    def filename(self) -> str:
        return self._filename

    @property
    def bytes_total(self) -> int:
        return self._bytes_total

    def file_meta(self) -> FileMeta:
        """Retourne les metadonnees + hash d'empreinte du fichier."""
        if isinstance(self._source, Path):
            with self._source.open("rb") as f:
                sha = compute_file_hash(f, self._bytes_total)
        elif isinstance(self._source, (bytes, bytearray)):
            sha = compute_file_hash(self._source, self._bytes_total)
        else:
            sha = compute_file_hash(self._source, self._bytes_total)
        return FileMeta(
            filename=self._filename,
            format=self.format_name(),
            bytes_total=self._bytes_total,
            sha256_prefix=sha,
        )

    @abstractmethod
    def format_name(self) -> SupportedFormat: ...

    @abstractmethod
    def preview(self, n_rows: int = 100) -> pd.DataFrame:
        """Renvoie les n_rows premieres lignes. Ne doit pas charger plus."""

    @abstractmethod
    def iter_chunks(self, chunk_size: int) -> Iterator[ImportChunk]:
        """Iterateur de DataFrames de taille <= chunk_size. Streaming.

        Chaque chunk doit tenir confortablement en RAM : taille typique
        10 000 lignes (ajustable par l'appelant).
        """

    def _as_stream(self) -> io.BufferedIOBase:
        """Renvoie un stream reutilisable pour la lecture reelle."""
        if isinstance(self._source, Path):
            return self._source.open("rb")
        if isinstance(self._source, (bytes, bytearray)):
            return io.BytesIO(self._source)
        # BytesIO / UploadedFile : repartir du debut
        self._source.seek(0)
        return self._source  # type: ignore[return-value]


# ---------- CSV ----------

class CSVImporter(FileImporter):
    """Lit un CSV en streaming via pandas.read_csv(chunksize=)."""

    def __init__(
        self,
        source: bytes | Path | io.BufferedIOBase,
        filename: str,
        sep: str = ",",
        encoding: str = "utf-8-sig",
        na_values: list[str] | None = None,
    ) -> None:
        super().__init__(source, filename)
        self._sep = sep
        self._encoding = encoding
        self._na_values = na_values or ["", "NA", "NaN", "null", "None"]

    def format_name(self) -> SupportedFormat:
        return "csv"

    def preview(self, n_rows: int = 100) -> pd.DataFrame:
        with self._as_stream() as stream:
            df = pd.read_csv(
                stream, sep=self._sep, encoding=self._encoding,
                na_values=self._na_values, nrows=n_rows,
            )
        return df

    def iter_chunks(self, chunk_size: int) -> Iterator[ImportChunk]:
        if chunk_size <= 0:
            raise ValueError("chunk_size doit etre > 0")
        bytes_cumul = 0
        with self._as_stream() as stream:
            reader = pd.read_csv(
                stream, sep=self._sep, encoding=self._encoding,
                na_values=self._na_values, chunksize=chunk_size,
            )
            for i, df in enumerate(reader):
                # Approximation : taille moyenne par ligne * rows + overhead
                bytes_cumul += int(df.memory_usage(deep=True).sum())
                yield ImportChunk(index=i, rows=df, bytes_read=bytes_cumul)


# ---------- JSON tableau ----------

class JSONImporter(FileImporter):
    """JSON tableau `[ {...}, {...} ]`.

    pandas ne supporte pas `read_json(chunksize=)` sur un JSON array classique
    (seulement sur JSON Lines). On charge donc le JSON en memoire une fois,
    puis on produit des chunks. **Limite** : adapte pour fichiers < 100 MB.
    Au dela, demandez un format JSONL.
    """

    def __init__(
        self, source: bytes | Path | io.BufferedIOBase, filename: str,
        encoding: str = "utf-8",
    ) -> None:
        super().__init__(source, filename)
        self._encoding = encoding

    def format_name(self) -> SupportedFormat:
        return "json"

    def _load_all(self) -> pd.DataFrame:
        with self._as_stream() as stream:
            data = json.loads(stream.read().decode(self._encoding))
        if not isinstance(data, list):
            raise ValueError(
                "Un JSON tableau est attendu (ex. `[ {...}, {...} ]`). "
                "Pour un objet unique ou un JSON Lines, utiliser un autre format."
            )
        return pd.DataFrame(data)

    def preview(self, n_rows: int = 100) -> pd.DataFrame:
        return self._load_all().head(n_rows)

    def iter_chunks(self, chunk_size: int) -> Iterator[ImportChunk]:
        df = self._load_all()
        total_bytes = int(df.memory_usage(deep=True).sum())
        for i, start in enumerate(range(0, len(df), chunk_size)):
            chunk = df.iloc[start:start + chunk_size].reset_index(drop=True)
            yield ImportChunk(
                index=i, rows=chunk,
                bytes_read=min(total_bytes, (start + len(chunk)) * (total_bytes // max(1, len(df)) + 1)),
            )


# ---------- JSON Lines (streaming vrai) ----------

class JSONLImporter(FileImporter):
    """JSON Lines : un objet JSON par ligne. **Vrai streaming**."""

    def __init__(
        self, source: bytes | Path | io.BufferedIOBase, filename: str,
        encoding: str = "utf-8",
    ) -> None:
        super().__init__(source, filename)
        self._encoding = encoding

    def format_name(self) -> SupportedFormat:
        return "jsonl"

    def preview(self, n_rows: int = 100) -> pd.DataFrame:
        rows: list[dict] = []
        with self._as_stream() as stream:
            text = io.TextIOWrapper(stream, encoding=self._encoding, newline="")
            for i, line in enumerate(text):
                if i >= n_rows:
                    break
                line = line.strip()
                if not line:
                    continue
                rows.append(json.loads(line))
        return pd.DataFrame(rows)

    def iter_chunks(self, chunk_size: int) -> Iterator[ImportChunk]:
        if chunk_size <= 0:
            raise ValueError("chunk_size doit etre > 0")
        buffer: list[dict] = []
        bytes_cumul = 0
        batch_idx = 0
        with self._as_stream() as stream:
            text = io.TextIOWrapper(stream, encoding=self._encoding, newline="")
            for line in text:
                if not line.strip():
                    continue
                bytes_cumul += len(line)
                buffer.append(json.loads(line))
                if len(buffer) >= chunk_size:
                    yield ImportChunk(
                        index=batch_idx,
                        rows=pd.DataFrame(buffer),
                        bytes_read=bytes_cumul,
                    )
                    buffer = []
                    batch_idx += 1
            if buffer:
                yield ImportChunk(
                    index=batch_idx,
                    rows=pd.DataFrame(buffer),
                    bytes_read=bytes_cumul,
                )


# ---------- Excel .xlsx / .xls ----------

class ExcelImporter(FileImporter):
    """Lit un classeur Excel (une seule feuille).

    - .xlsx : engine 'openpyxl' (pur Python, OK sur SCC)
    - .xls  : engine 'xlrd' avec xlrd<2.0 (xlrd>=2.0 a retire le support .xls)

    Pas de vrai streaming cote pandas pour Excel : on charge la feuille en RAM
    puis on decoupe en chunks. Limite documentee : ~500 Mo RAM pour un classeur
    Excel de ~50-100 Mo. Pour de plus gros volumes, demander une conversion CSV.
    """

    def __init__(
        self,
        source: bytes | Path | io.BufferedIOBase,
        filename: str,
        engine: str = "openpyxl",
        sheet_name: str | int = 0,
    ) -> None:
        super().__init__(source, filename)
        self._engine = engine
        self._sheet_name = sheet_name

    def format_name(self) -> SupportedFormat:
        return "xlsx" if self._engine == "openpyxl" else "xls"

    def list_sheets(self) -> list[str]:
        """Retourne la liste des feuilles pour que l'UI permette le choix."""
        with self._as_stream() as stream:
            # ExcelFile avec le bon engine
            xl = pd.ExcelFile(stream, engine=self._engine)
            return list(xl.sheet_names)

    def _load_all(self) -> pd.DataFrame:
        with self._as_stream() as stream:
            return pd.read_excel(stream, sheet_name=self._sheet_name, engine=self._engine)

    def preview(self, n_rows: int = 100) -> pd.DataFrame:
        with self._as_stream() as stream:
            return pd.read_excel(
                stream, sheet_name=self._sheet_name, engine=self._engine,
                nrows=n_rows,
            )

    def iter_chunks(self, chunk_size: int) -> Iterator[ImportChunk]:
        if chunk_size <= 0:
            raise ValueError("chunk_size doit etre > 0")
        df = self._load_all()
        total_bytes = int(df.memory_usage(deep=True).sum())
        for i, start in enumerate(range(0, len(df), chunk_size)):
            chunk = df.iloc[start:start + chunk_size].reset_index(drop=True)
            yield ImportChunk(
                index=i, rows=chunk,
                bytes_read=min(total_bytes,
                               (start + len(chunk)) * (total_bytes // max(1, len(df)) + 1)),
            )


# ---------- factory ----------

def make_importer(
    filename: str,
    source: bytes | Path | io.BufferedIOBase,
    **kwargs: Any,
) -> FileImporter:
    """Instancie l'importer adapte a l'extension du fichier.

    Levera NotImplementedError pour xlsx/xls (Phase C) et ParquetError
    (Parquet hors scope SCC).
    """
    lower = filename.lower()
    if lower.endswith(".csv") or lower.endswith(".tsv") or lower.endswith(".txt"):
        sep = kwargs.pop("sep", ",") if lower.endswith(".csv") else "\t"
        return CSVImporter(source, filename, sep=sep, **kwargs)
    if lower.endswith(".jsonl") or lower.endswith(".ndjson"):
        return JSONLImporter(source, filename, **kwargs)
    if lower.endswith(".json"):
        return JSONImporter(source, filename, **kwargs)
    if lower.endswith(".xlsx"):
        return ExcelImporter(source, filename, engine="openpyxl", **kwargs)
    if lower.endswith(".xls"):
        return ExcelImporter(source, filename, engine="xlrd", **kwargs)
    if lower.endswith(".parquet"):
        raise NotImplementedError(
            "Parquet non supporte : pas de wheel pyarrow Python 3.14 sur SCC. "
            "Convertir en CSV ou JSONL."
        )
    raise ValueError(f"Format non reconnu : {filename}")
