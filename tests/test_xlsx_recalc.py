"""Workbooks whose formulas have no saved values are recalculated before indexing (ADR-058)."""

import datetime as dt
import os
import stat
from pathlib import Path

import pytest
from openpyxl import Workbook

from servers import xlsx_recalc as rc


def _book(path: Path, formula: bool = True) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.append(["qty", "price", "value"])
    ws.append([2, 3.5, "=A2*B2" if formula else 7.0])
    wb.save(path)  # openpyxl saves formulas with no results, like the demo's 7-Eleven workbook
    return path


def _fake_soffice(tmp_path: Path, body: str) -> str:
    script = tmp_path / "soffice"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("ME3_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


def test_a_formula_without_a_saved_value_is_found(tmp_path):
    assert rc.needs_recalc(_book(tmp_path / "f.xlsx"))
    assert not rc.needs_recalc(_book(tmp_path / "plain.xlsx", formula=False))
    (tmp_path / "bad.xlsx").write_text("not a zip")
    assert not rc.needs_recalc(tmp_path / "bad.xlsx")


def test_without_libreoffice_the_original_is_read(data, monkeypatch):
    monkeypatch.setattr(rc, "soffice", lambda: None)
    book = _book(data / "f.xlsx")
    assert rc.recalculated(book) == (book, None)


def test_the_copy_is_cached_by_content_and_day_and_the_original_kept(data, monkeypatch):
    # Stands in for LibreOffice: copies the input (last argument) into --outdir.
    fake = _fake_soffice(data, 'out=""; prev=""; for a in "$@"; do [ "$prev" = "--outdir" ] && out="$a"; prev="$a"; '
                               'last="$a"; done; mkdir -p "$out"; cp "$last" "$out/"; echo x >> "$out/../calls"\n')
    monkeypatch.setenv("ME3_SOFFICE", fake)
    book = _book(data / "f.xlsx")
    before = book.read_bytes()
    day1, day2 = dt.date(2026, 12, 4), dt.date(2026, 12, 5)
    first, used = rc.recalculated(book, today=day1)
    assert used == "2026-12-04" and first.parent == rc.cache_dir() and first.name.endswith("-2026-12-04.xlsx")
    assert rc.recalculated(book, today=day1) == (first, used)  # cached: no second run
    second, used2 = rc.recalculated(book, today=day2)
    assert used2 == "2026-12-05" and not first.exists() and second.exists()  # one copy per file
    assert book.read_bytes() == before


def test_a_failing_libreoffice_falls_back_to_the_original(data, monkeypatch):
    monkeypatch.setenv("ME3_SOFFICE", _fake_soffice(data, "exit 3\n"))
    book = _book(data / "f.xlsx")
    assert rc.recalculated(book) == (book, None)


@pytest.mark.skipif(rc.soffice() is None, reason="LibreOffice is not installed here")
def test_libreoffice_fills_the_values(data):
    from openpyxl import load_workbook

    out, day = rc.recalculated(_book(data / "f.xlsx"))
    assert day and load_workbook(out, data_only=True).active["C2"].value == 7


COPY_INTO_OUTDIR = ('out=""; prev=""; for a in "$@"; do [ "$prev" = "--outdir" ] && out="$a"; prev="$a"; '
                    'last="$a"; done; mkdir -p "$out"; cp "$last" "$out/"\n')


def test_computed_copies_pair_each_workbook_with_its_copy(data, monkeypatch):
    """A command in the sandbox reads the computed copy in place of the original (ADR-058)."""
    monkeypatch.setenv("ME3_SOFFICE", _fake_soffice(data, COPY_INTO_OUTDIR))
    docs = data / "documents" / "me4"
    docs.mkdir(parents=True)
    assert rc.computed_copies([docs]) == []  # no cache yet
    book = _book(docs / "store.xlsx")
    _book(docs / "plain.xlsx", formula=False)  # saved values: never copied
    copy, _ = rc.recalculated(book, today=dt.date(2026, 12, 4))
    other = docs / "other.xlsx"  # the same size but other content: hashed, and not matched
    raw = bytearray(book.read_bytes())
    raw[-1] ^= 1  # one byte of the zip trailer
    other.write_bytes(bytes(raw))
    assert rc.computed_copies([docs]) == [(book.resolve(), copy.resolve())]
    assert rc.computed_copies([data / "documents" / "customers"]) == []  # another scope, missing folder
    book.write_bytes(book.read_bytes() + b"\0")  # changed since: its old copy no longer applies
    assert rc.computed_copies([docs]) == []
