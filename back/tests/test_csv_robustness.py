"""Tests de robustesse du CSVImporter (P1+P2) :
- detection auto separateur et encodage (sniffer + charset_normalizer)
- 3 strategies de lignes malformees : error / skip / quarantine
- override manuel sep/encoding
- override garde la fonctionnalite de streaming (chunksize)
"""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from core.file_importer import (
    BadLineStrategy,
    CSVImporter,
    detect_dialect,
)


# ---------- dialecte ----------

def test_detect_dialect_comma():
    d = detect_dialect(b"a,b,c\n1,2,3\n4,5,6\n")
    assert d.sep == "," and d.detected


def test_detect_dialect_semicolon():
    d = detect_dialect(b"a;b;c\n1;2;3\n4;5;6\n")
    assert d.sep == ";" and d.detected


def test_detect_dialect_tab():
    d = detect_dialect(b"a\tb\tc\n1\t2\t3\n4\t5\t6\n")
    assert d.sep == "\t" and d.detected


def test_detect_dialect_pipe():
    d = detect_dialect(b"a|b|c\n1|2|3\n4|5|6\n")
    assert d.sep == "|" and d.detected


def test_detect_dialect_sep_override():
    """Si l'utilisateur impose un separateur, il est conserve."""
    d = detect_dialect(b"a,b,c\n1,2,3\n", sep_override=";")
    assert d.sep == ";"
    assert d.detected is False


def test_detect_encoding_utf8():
    d = detect_dialect("héllo,world\n1,2\n".encode("utf-8"))
    assert d.encoding in ("utf-8", "utf-8-sig")


def test_detect_encoding_latin1():
    """UTF-8 echoue -> charset_normalizer prend le relais."""
    d = detect_dialect("café,x\n1,2\n".encode("latin-1"))
    assert d.encoding != "utf-8"


def test_detect_encoding_utf8_bom():
    d = detect_dialect(b"\xef\xbb\xbfa,b\n1,2\n")
    assert d.encoding == "utf-8-sig"


def test_detect_encoding_override_is_kept():
    d = detect_dialect("café\n".encode("latin-1"), encoding_override="cp1252")
    assert d.encoding == "cp1252"


# ---------- integration CSVImporter : lecture ----------

def test_csv_importer_auto_detects_semicolon_delimiter():
    """Le bug originel : sep='.' en dur -> echec sur ';'. Doit passer maintenant."""
    data = b"a;b;c\n1;2;3\n4;5;6\n"
    imp = CSVImporter(data, "x.csv")
    df = imp.preview(n_rows=10)
    assert list(df.columns) == ["a", "b", "c"]
    assert len(df) == 2


def test_csv_importer_streaming_chunks_with_semicolon():
    """Verifie que le chunking fonctionne aussi avec un dialecte detecte."""
    data = b"a;b\n" + b"".join(f"{i};{i*2}\n".encode() for i in range(50))
    imp = CSVImporter(data, "x.csv")
    chunks = list(imp.iter_chunks(chunk_size=15))
    assert sum(len(c.rows) for c in chunks) == 50


def test_csv_importer_latin1_works():
    """Encoding latin-1 avec accents : plus d'UnicodeDecodeError."""
    data = "a,b\nhéllo,café\n".encode("latin-1")
    imp = CSVImporter(data, "x.csv")
    df = imp.preview(n_rows=10)
    # En utf-8 ça aurait planté, ici on doit avoir 1 ligne lisible
    assert len(df) == 1


# ---------- strategies lignes malformees ----------

_MIXED = b"a,b,c\n1,2,3\n4,5,6\n7,8,9,10,11\n12,13,14\n"


def test_bad_line_strategy_error_raises(tmp_path: Path):
    """Strategie error = pandas ParserError propagee (defaut safe)."""
    imp = CSVImporter(_MIXED, "mix.csv", bad_lines_strategy=BadLineStrategy.error)
    with pytest.raises(Exception, match="Expected|tokenizing|Error"):
        list(imp.iter_chunks(chunk_size=100))


def test_bad_line_strategy_skip_continues(tmp_path: Path):
    """Strategie skip = ligne malformee ignoree, import continue."""
    imp = CSVImporter(_MIXED, "mix.csv", bad_lines_strategy=BadLineStrategy.skip)
    chunks = list(imp.iter_chunks(chunk_size=100))
    total = sum(len(c.rows) for c in chunks)
    assert total == 3   # 4 bonnes lignes - 1 malformee skippee


def test_bad_line_strategy_quarantine_captures(tmp_path: Path):
    """Strategie quarantine = les lignes mauvaises sont stockees dans rejected_lines."""
    imp = CSVImporter(_MIXED, "mix.csv", bad_lines_strategy=BadLineStrategy.quarantine)
    list(imp.iter_chunks(chunk_size=100))
    rejected = imp.rejected_lines
    assert len(rejected) >= 1
    # La ligne malformee contient 5 champs
    assert len(rejected[0].raw) == 5


def test_rejected_lines_resets_between_runs():
    """Un 2e iter_chunks ne cumule pas avec le 1er."""
    imp = CSVImporter(_MIXED, "mix.csv", bad_lines_strategy=BadLineStrategy.quarantine)
    list(imp.iter_chunks(chunk_size=100))
    first_count = len(imp.rejected_lines)
    list(imp.iter_chunks(chunk_size=100))
    assert len(imp.rejected_lines) == first_count   # reset puis meme resultat


# ---------- champs avec virgules dans guillemets ----------

def test_csv_importer_quoted_commas():
    data = b'a,b\n"x, with comma","y"\n"hello","world"\n'
    imp = CSVImporter(data, "x.csv")
    df = imp.preview(10)
    assert len(df) == 2
    assert df.iloc[0]["a"] == "x, with comma"


# ---------- override manuel conserve ----------

def test_manual_sep_overrides_detection():
    """L'utilisateur force ';' meme si le sniffer croit lire ','."""
    data = b"a,b,c\n1,2,3\n"
    imp = CSVImporter(data, "x.csv", sep=";")
    assert imp.dialect.sep == ";"
    assert imp.dialect.detected is False


def test_manual_encoding_overrides_detection():
    data = b"a,b\n1,2\n"
    imp = CSVImporter(data, "x.csv", encoding="cp1252")
    assert imp.dialect.encoding == "cp1252"
