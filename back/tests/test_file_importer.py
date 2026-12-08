"""Tests des importers de fichiers (Phase B)."""
from __future__ import annotations

import io
import json
from pathlib import Path

import pandas as pd
import pytest

from core.file_importer import (
    HASH_PREFIX_BYTES,
    CSVImporter,
    JSONImporter,
    JSONLImporter,
    compute_file_hash,
    make_importer,
)


# ---------- hash ----------

def test_compute_file_hash_bytes_stable():
    h1 = compute_file_hash(b"hello world", 11)
    h2 = compute_file_hash(b"hello world", 11)
    assert h1 == h2


def test_compute_file_hash_differs_for_different_content():
    assert compute_file_hash(b"a", 1) != compute_file_hash(b"b", 1)


def test_compute_file_hash_includes_total_size():
    """Meme prefixe + taille differente -> hash different."""
    h1 = compute_file_hash(b"aaa", 3)
    h2 = compute_file_hash(b"aaa", 999)
    assert h1 != h2


def test_compute_file_hash_truncated_at_prefix():
    """Au dela de HASH_PREFIX_BYTES, le contenu n'entre pas dans le hash."""
    base = b"x" * HASH_PREFIX_BYTES
    assert compute_file_hash(base + b"A", len(base) + 1) == \
           compute_file_hash(base + b"B", len(base) + 1)


def test_compute_file_hash_stream_resets():
    """Hasher un stream doit le rembobiner apres pour qu'il reste lisible."""
    stream = io.BytesIO(b"hello")
    compute_file_hash(stream, 5)
    assert stream.read() == b"hello"


# ---------- CSV ----------

def test_csv_importer_preview(tmp_path: Path):
    p = tmp_path / "d.csv"
    p.write_bytes(b"a,b\n1,x\n2,y\n3,z\n")
    imp = CSVImporter(p, "d.csv")
    df = imp.preview(n_rows=2)
    assert len(df) == 2
    assert list(df.columns) == ["a", "b"]


def test_csv_importer_streams_multiple_chunks(tmp_path: Path):
    p = tmp_path / "big.csv"
    lines = [b"id,n\n"] + [f"{i},{i*10}\n".encode() for i in range(100)]
    p.write_bytes(b"".join(lines))

    imp = CSVImporter(p, "big.csv")
    chunks = list(imp.iter_chunks(chunk_size=30))
    assert len(chunks) == 4  # 30, 30, 30, 10
    assert sum(len(c.rows) for c in chunks) == 100
    assert all(list(c.rows.columns) == ["id", "n"] for c in chunks)


def test_csv_importer_from_bytes():
    data = b"name,age\nAlice,30\nBob,25\n"
    imp = CSVImporter(data, "x.csv")
    chunks = list(imp.iter_chunks(chunk_size=10))
    assert len(chunks) == 1
    assert len(chunks[0].rows) == 2


def test_csv_importer_file_meta(tmp_path: Path):
    p = tmp_path / "f.csv"
    p.write_bytes(b"a,b\n1,2\n")
    meta = CSVImporter(p, "f.csv").file_meta()
    assert meta.filename == "f.csv"
    assert meta.format == "csv"
    assert meta.bytes_total == 8
    assert len(meta.sha256_prefix) == 64  # hex SHA-256


def test_csv_importer_chunk_size_invalid():
    imp = CSVImporter(b"a\n1\n", "x.csv")
    with pytest.raises(ValueError):
        list(imp.iter_chunks(chunk_size=0))


# ---------- JSON tableau ----------

def test_json_importer_from_bytes():
    data = json.dumps([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]).encode()
    imp = JSONImporter(data, "x.json")
    assert len(imp.preview(100)) == 2
    chunks = list(imp.iter_chunks(chunk_size=1))
    assert len(chunks) == 2
    assert chunks[0].rows.iloc[0]["a"] == 1


def test_json_importer_rejects_object():
    data = json.dumps({"a": 1}).encode()
    imp = JSONImporter(data, "x.json")
    with pytest.raises(ValueError, match="tableau"):
        list(imp.iter_chunks(chunk_size=1))


# ---------- JSONL (streaming vrai) ----------

def test_jsonl_importer_streams(tmp_path: Path):
    p = tmp_path / "x.jsonl"
    lines = [json.dumps({"i": i, "v": i * 2}) for i in range(50)]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    imp = JSONLImporter(p, "x.jsonl")
    assert len(imp.preview(10)) == 10

    chunks = list(imp.iter_chunks(chunk_size=15))
    total = sum(len(c.rows) for c in chunks)
    assert total == 50
    assert len(chunks) == 4  # 15, 15, 15, 5


def test_jsonl_importer_ignores_blank_lines():
    data = b'{"a":1}\n\n{"a":2}\n'
    imp = JSONLImporter(data, "x.jsonl")
    chunks = list(imp.iter_chunks(chunk_size=10))
    assert sum(len(c.rows) for c in chunks) == 2


# ---------- factory ----------

@pytest.mark.parametrize("name, cls_name", [
    ("x.csv", "CSVImporter"),
    ("x.tsv", "CSVImporter"),
    ("x.json", "JSONImporter"),
    ("x.jsonl", "JSONLImporter"),
    ("x.ndjson", "JSONLImporter"),
])
def test_make_importer_dispatch(name: str, cls_name: str):
    imp = make_importer(name, b"a,b\n1,2\n")
    assert type(imp).__name__ == cls_name


def test_make_importer_dispatches_xlsx_and_xls():
    """Depuis Phase C, xlsx / xls dispatchent sur ExcelImporter."""
    from core.file_importer import ExcelImporter
    imp_xlsx = make_importer("x.xlsx", b"")
    imp_xls = make_importer("x.xls", b"")
    assert isinstance(imp_xlsx, ExcelImporter)
    assert isinstance(imp_xls, ExcelImporter)
    assert imp_xlsx.format_name() == "xlsx"
    assert imp_xls.format_name() == "xls"


def test_make_importer_raises_on_parquet():
    with pytest.raises(NotImplementedError, match="Parquet"):
        make_importer("x.parquet", b"")


# ---------- Excel ----------

def _build_xlsx(tmp_path: Path, sheet_name: str = "Sheet1") -> Path:
    """Genere un xlsx reel via openpyxl."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(["id", "nom", "valeur"])
    for i in range(1, 51):
        ws.append([i, f"n{i}", i * 1.5])
    p = tmp_path / "test.xlsx"
    wb.save(p)
    return p


def test_excel_importer_preview_xlsx(tmp_path: Path):
    from core.file_importer import ExcelImporter
    p = _build_xlsx(tmp_path)
    imp = ExcelImporter(p, "test.xlsx", engine="openpyxl")
    df = imp.preview(n_rows=10)
    assert len(df) == 10
    assert list(df.columns) == ["id", "nom", "valeur"]


def test_excel_importer_chunking(tmp_path: Path):
    from core.file_importer import ExcelImporter
    p = _build_xlsx(tmp_path)
    imp = ExcelImporter(p, "test.xlsx", engine="openpyxl")
    chunks = list(imp.iter_chunks(chunk_size=20))
    assert len(chunks) == 3  # 20 + 20 + 10
    assert sum(len(c.rows) for c in chunks) == 50


def test_excel_importer_list_sheets(tmp_path: Path):
    from core.file_importer import ExcelImporter
    p = _build_xlsx(tmp_path, sheet_name="Donnees")
    imp = ExcelImporter(p, "test.xlsx", engine="openpyxl")
    assert imp.list_sheets() == ["Donnees"]


def test_excel_importer_file_meta(tmp_path: Path):
    from core.file_importer import ExcelImporter
    p = _build_xlsx(tmp_path)
    meta = ExcelImporter(p, "test.xlsx", engine="openpyxl").file_meta()
    assert meta.format == "xlsx"
    assert meta.bytes_total > 0
    assert len(meta.sha256_prefix) == 64


def test_make_importer_unknown_format():
    with pytest.raises(ValueError, match="non reconnu"):
        make_importer("x.wat", b"")
