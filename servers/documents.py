"""Text from the document types the tools read, one unit per page, slide, or sheet (ADR-052).

A unit knows where it sits (``page 7``, ``slide 4``, ``sheet trucks``), so an answer can cite it.
A unit whose content is a picture with no text (a scanned page, a chart slide, an image file) is
marked ``visual``, and the vision pass in servers/vision.py reads it later.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

TEXT_TYPES = {".txt", ".md", ".csv", ".log", ".json", ".yaml", ".yml", ".py", ".html"}
IMAGE_TYPES = {".png", ".jpg", ".jpeg"}
PAGED_TYPES = {".pdf", ".pptx"}
DOCUMENT_TYPES = TEXT_TYPES | IMAGE_TYPES | {".pdf", ".docx", ".xlsx", ".pptx"}
# Above this a CSV is streamed into SQL and only a sample is searchable (ADR-053). ME3_LARGE_CSV_MB
# changes it for a run; the parse processes inherit the environment.
LARGE_CSV_BYTES = int(float(os.environ.get("ME3_LARGE_CSV_MB", "1")) * 1_000_000)
CSV_SAMPLE_ROWS = 2_000
SCAN_CHARS = 40  # a PDF page with less text than this and a picture on it is a scan
SLIDE_TEXT_CHARS = 80  # a slide with a picture and less text than this besides its title is a chart
PDFIUM = threading.RLock()  # pdfium is not thread safe: every call in a process goes through this lock


@dataclass
class Table:
    """A table with a header row, for read-only SQL (ADR-053)."""

    loc: str  # "", "sheet trucks", "table 2", "slide 3"
    header: list[str]
    rows: list[list[str]]  # every row, or for a large CSV a sample to infer the column types
    source: str = ""  # a large CSV: the writer streams every row from this file (ADR-053)
    row_count: int = 0  # the rows in ``source``


TOTAL_ROW = re.compile(r"\s*(grand\s+|sub-?)?totals?\s*:?\s*", re.IGNORECASE)


@dataclass
class Unit:
    loc: str  # "page 7", "slide 4", "sheet trucks", or "" for a document with no pages
    text: str
    visual: bool = False  # a picture the text does not cover: the vision pass reads it
    tables: list[Table] = field(default_factory=list)


def extract_units(path: Path) -> list[Unit]:
    kind = path.suffix.lower()
    if kind == ".pdf":
        return list(_pdf_units(path))
    if kind == ".pptx":
        return list(_pptx_units(path))
    if kind == ".docx":
        text, tables = _docx(path)
        return [Unit("", text, tables=tables)]
    if kind == ".xlsx":
        return list(_xlsx_units(path))
    if kind in IMAGE_TYPES:
        return [Unit("", "", visual=True)]
    if kind == ".csv" and path.stat().st_size > LARGE_CSV_BYTES:
        return _large_csv_units(path)
    text = path.read_text(errors="replace")
    if kind == ".csv":
        return [Unit("", text, tables=[t for t in [_csv_table(text)] if t])]
    return [Unit("", text)]


def _clean(rows: list[list]) -> list[list[str]]:
    return [[("" if c is None else str(c)).strip() for c in r] for r in rows if any(("" if c is None else str(c)).strip() for c in r)]


def as_table(loc: str, rows: list[list], min_rows: int = 1) -> Table | None:
    """A header row and at least ``min_rows`` data rows, or nothing."""
    rows = _clean(rows)
    if len(rows) < 1 + min_rows or not any(rows[0]):
        return None
    width = len(rows[0])
    # A row that only sums the others ("TOTAL", "Grand total") stays in the text but not in SQL,
    # or every SUM counts it twice: 128 open-all-day branches instead of 64 (Dec 4).
    body = [r for r in rows[1:] if not TOTAL_ROW.fullmatch(r[0])]
    if len(body) < min_rows:
        return None
    return Table(loc, rows[0], [(r + [""] * width)[:width] for r in body])


def _csv_table(text: str) -> Table | None:
    import csv
    import io

    return as_table("", list(csv.reader(io.StringIO(text))))


def _large_csv_units(path: Path) -> list[Unit]:
    """A CSV too big to hold in memory: a sample for search and for the column types, and a note
    that sends counts and lookups to query_table. The full table is streamed in by the writer."""
    import csv

    with path.open(newline="", errors="replace") as fh:
        reader = csv.reader(fh)
        head = [r for _, r in zip(range(CSV_SAMPLE_ROWS + 1), reader)]
        count = len(head) - 1 + sum(1 for r in reader if any(c.strip() for c in r))
    table = as_table("", head)
    if table is None:
        return [Unit("", "")]
    table.source, table.row_count = str(path), count
    import io

    buf = io.StringIO()
    csv.writer(buf).writerows(head)
    note = (f"{path.name} is a table of {count:,} rows with the columns {', '.join(table.header)}. "
            f"Only the first {len(head) - 1:,} rows are searchable; use query_table for counts, sums, "
            "and lookups over all of them.")  # fmt: skip
    return [Unit("", buf.getvalue(), tables=[table]), Unit("", note)]


def extract_text(path: Path) -> str:
    """The whole document as one text, for the tools that do not need locations."""
    return "\n".join(u.text for u in extract_units(path))


def page_count(path: Path) -> int:
    """Pages of a PDF or slides of a deck, without reading their text."""
    if path.suffix.lower() == ".pdf":
        import pypdfium2 as pdfium

        with PDFIUM:
            doc = pdfium.PdfDocument(path)
            try:
                return len(doc)
            finally:
                doc.close()
    return len(extract_units(path))


def extract_unit(path: Path, number: int) -> Unit:
    """One page of a PDF (opened alone, so a long scan stays quick) or one slide of a deck."""
    if path.suffix.lower() == ".pdf":
        import pypdfium2 as pdfium

        with PDFIUM:
            doc = pdfium.PdfDocument(path)
            try:
                return _pdf_page(doc, number - 1)
            finally:
                doc.close()
    return extract_units(path)[number - 1]


def _pdf_page(doc, i: int) -> Unit:
    import pypdfium2.raw as raw

    page = doc[i]
    try:
        text = page.get_textpage().get_text_bounded()
        scan = len(text.strip()) < SCAN_CHARS and any(page.get_objects(filter=(raw.FPDF_PAGEOBJ_IMAGE,)))
        return Unit(f"page {i + 1}", text.replace("\r\n", "\n").replace("\r", "\n"), visual=scan)
    finally:
        page.close()


def _pdf_units(path: Path) -> Iterator[Unit]:
    import pypdfium2 as pdfium

    with PDFIUM:
        doc = pdfium.PdfDocument(path)
        try:
            units = [_pdf_page(doc, i) for i in range(len(doc))]
        finally:
            doc.close()
    yield from units


def table_lines(rows: list[list[str]]) -> list[str]:
    """One line per row with its column names, as csv rows are indexed, so a row makes sense alone."""
    rows = [[(c or "").strip() for c in r] for r in rows if any((c or "").strip() for c in r)]
    if not rows:
        return []
    header, body = rows[0], rows[1:]
    if not body:
        return [" | ".join(header)]
    return ["; ".join(f"{h}: {v}" if h else v for h, v in zip(header, r) if v) for r in body]


def _docx(path: Path) -> tuple[str, list[Table]]:
    """Paragraphs and tables in document order. Headings become markdown headings, so the index
    can tell which section a chunk sits under."""
    from docx import Document
    from docx.table import Table as DocxTable

    lines, tables = [], []
    for block in Document(str(path)).iter_inner_content():
        if isinstance(block, DocxTable):
            rows = [[c.text for c in row.cells] for row in block.rows]
            lines += table_lines(rows)
            if t := as_table(f"table {len(tables) + 1}", rows, min_rows=2):
                tables.append(t)
            continue
        style = (block.style.name if block.style is not None else "") or ""
        level = style.removeprefix("Heading ").strip()
        if level.isdigit() and block.text.strip():
            lines.append(f"{'#' * min(int(level), 6)} {block.text.strip()}")
        elif style == "Title" and block.text.strip():
            lines.append(f"# {block.text.strip()}")
        else:
            lines.append(block.text)
    return "\n".join(lines), tables


def _shapes(shapes) -> Iterator:
    for s in shapes:
        if s.shape_type is not None and s.shape_type == 6:  # MSO_SHAPE_TYPE.GROUP
            yield from _shapes(s.shapes)
        else:
            yield s


def _pptx_units(path: Path) -> Iterator[Unit]:
    from pptx import Presentation

    for n, slide in enumerate(Presentation(str(path)).slides, 1):
        title_shape = slide.shapes.title
        title = title_shape.text_frame.text.strip() if title_shape is not None else ""
        lines, body_chars, pictures, tables = ([f"# {title}"] if title else []), 0, 0, []
        for s in _shapes(slide.shapes):
            if title_shape is not None and s.shape_id == title_shape.shape_id:
                continue
            if getattr(s, "has_table", False) and s.has_table:
                cells = [[c.text for c in row.cells] for row in s.table.rows]
                rows = table_lines(cells)
                lines += rows
                body_chars += sum(map(len, rows))
                if t := as_table(f"slide {n}", cells, min_rows=2):
                    tables.append(t)
            elif s.has_text_frame and s.text_frame.text.strip():
                lines.append(s.text_frame.text)
                body_chars += len(s.text_frame.text.strip())
            if s.shape_type == 13:  # MSO_SHAPE_TYPE.PICTURE
                pictures += 1
        if slide.has_notes_slide and (notes := slide.notes_slide.notes_text_frame.text.strip()):
            lines.append(f"Speaker notes: {notes}")
        yield Unit(f"slide {n}", "\n".join(lines), visual=pictures > 0 and body_chars < SLIDE_TEXT_CHARS, tables=tables)


def _xlsx_units(path: Path) -> Iterator[Unit]:
    from openpyxl import load_workbook

    from servers.xlsx_recalc import recalculated

    # Formulas with no saved values are recalculated first (ADR-058); the original stays as it is.
    source, day = recalculated(path)
    note = f"Formula values computed on {day}, the day this workbook was indexed." if day else ""
    book = load_workbook(source, read_only=True, data_only=True)
    try:
        for sheet in book:
            rows = [["" if c is None else str(c) for c in row] for row in sheet.iter_rows(values_only=True)]
            table = as_table(f"sheet {sheet.title}", rows)
            lines = table_lines(rows)
            text = "\n".join([note, *lines] if note and lines else lines)
            yield Unit(f"sheet {sheet.title}", text, tables=[table] if table else [])
    finally:
        book.close()


def slide_pictures(path: Path, number: int) -> list[tuple[bytes, str]]:
    """The pictures on one slide, for the vision pass."""
    from pptx import Presentation

    slide = Presentation(str(path)).slides[number - 1]
    return [(s.image.blob, s.image.content_type) for s in _shapes(slide.shapes) if s.shape_type == 13]
