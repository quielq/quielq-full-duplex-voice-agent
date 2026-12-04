"""Docs MCP server: keyword search over local documents, with BM25 on SQLite FTS5 (ADR-021).

The index lives at $ME3_DATA_DIR/docs_index.db (servers/doc_index.py). Documents stay where they
are, under the documents and workspace folders. No embeddings: only VAD, Smart Turn, and audio run
locally. Words are stemmed, so "renewals" finds "renewal", and each hit carries its document's
title, the heading it sits under, and its page, slide, or sheet, so the model can say where an
answer came from (ADR-050, ADR-052).

Pages that are pictures (scans, chart slides, image files) are read by the vision pass
(servers/vision.py) in the background when the ``vision`` stage is on, and at once when the agent
reads such a page.

A document agent (ADR-039) starts this server with ME3_DOC_SCOPE, a comma-separated list of
folders or files under the documents folder. Every tool then sees only those paths, so the
agent cannot read another agent's documents whatever the model asks for.
"""

from __future__ import annotations

import csv
import io
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from servers import doc_index, doc_tables, vision
from servers.common import (OutsideRoots, ScopeError, ToolCallLog, doc_scope, documents_dir, inside, serve,  # noqa: F401
                            workspace_dir)  # fmt: skip
from servers.doc_index import CHUNK_CHARS, OVERLAP_CHARS, csv_rows, files_under
from servers.documents import PAGED_TYPES, Unit, extract_unit, extract_units, page_count

mcp = FastMCP("docs", instructions="Index local documents, then search them by keyword.")
mcp.add_middleware(ToolCallLog("docs"))

__all__ = ["CHUNK_CHARS", "OVERLAP_CHARS", "csv_rows"]
SNIPPET_CHARS = 500
LABEL_CHARS = 60  # a matching line shorter than this brings the line after it
READ_CHARS = 12000  # one read_document page of plain text: the customer list fits in one
ROW_PREVIEW_CHARS = 240
TABLES_DESCRIBED = 20  # each table is read to describe it, so only the first few
HEADING = doc_index.HEADING
SUFFIXES = ("ations", "ation", "ings", "ing", "ies", "ed", "es", "ly", "al", "s")
NO_TEXT = "This page is a picture with no text layer, and the vision pass is off or has no budget left."
_scope_indexed = False
_vision: vision.VisionPass | None = None
_vision_checked = False


def scope() -> list[Path] | None:
    """The folders and files a document agent may see, or None for the generalist."""
    return doc_scope()


def _roots() -> list[Path]:
    return scope() or [documents_dir(), workspace_dir()]


def _in_scope_sql(roots: list[Path]) -> tuple[str, list]:
    """A WHERE clause that keeps only chunks under the roots. substr, not LIKE: folder names have _."""
    parts, args = [], []
    for r in roots:
        parts.append("(path = ? OR substr(path, 1, ?) = ?)")
        args += [str(r), len(str(r)) + 1, str(r) + os.sep]
    return " OR ".join(parts), args


def stem(word: str) -> str:
    """A rough stem, only for picking snippet lines. The index itself uses SQLite's Porter stemmer."""
    for suffix in SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def snippet(text: str, words: set[str]) -> str:
    """The lines of a chunk that match the query, best first, up to SNIPPET_CHARS. A chunk of CSV
    rows is about 1,600 characters, so its first 500 often miss the row that matched."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    scored = []
    for i, line in enumerate(lines):
        found = [stem(w) for w in re.findall(r"\w+", line.lower())]
        if hits := sum(found.count(stem(w)) for w in words):
            scored.append((-hits, i, line))
    if not scored:
        return text[:SNIPPET_CHARS]
    picked: dict[int, str] = {}
    size = 0
    for _, i, line in sorted(scored):
        # A short match is usually a label, and its value is on the next line: an org chart's
        # "Chancellor" over the name, a form's "Branch Manager:" over the person (Dec 4).
        take = [i, i + 1] if len(line) < LABEL_CHARS and i + 1 < len(lines) else [i]
        for j in take:
            if j in picked:
                continue
            if picked and size + len(lines[j]) > SNIPPET_CHARS:
                return "\n".join(picked[k] for k in sorted(picked))
            picked[j] = lines[j][:SNIPPET_CHARS]
            size += len(lines[j]) + 1
    return "\n".join(picked[k] for k in sorted(picked))  # back in document order


def section_at(chunk: str, found: str, before: str) -> str:
    """The heading over the matched text: the last one inside the chunk above the match, or the
    heading the chunk started under."""
    at = chunk.find(found.splitlines()[0]) if found else -1
    inside_chunk = [m.group(1) for m in HEADING.finditer(chunk) if m.start() <= at]
    return inside_chunk[-1] if inside_chunk else before


def _shown(path: Path) -> str:
    """The name the model sees: relative to the documents folder when scoped, else the file name."""
    if scope() is not None:
        return str(path.relative_to(documents_dir().resolve()))
    return path.name


def _vision_pass() -> vision.VisionPass | None:
    """The vision pass for this server, started on first use when the stage is on."""
    global _vision, _vision_checked
    if not _vision_checked:
        _vision_checked = True
        if (read := vision.reader()) is not None:
            _vision = vision.VisionPass(read)
            if os.environ.get("ME3_VISION_BACKGROUND", "1") != "0":
                _vision.start()
    return _vision


def _ingest(roots: list[Path], rebuild: bool = False) -> dict:
    return doc_index.fast_pass(roots, rebuild, procs=int(os.environ.get("ME3_PARSE_PROCESSES", 3)), wait=False)


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def index_documents(
    path: Annotated[str | None, Field(description="A file or folder. Leave empty for all documents")] = None,
    rebuild: Annotated[bool, Field(description="Start the index again")] = False,
) -> dict:
    """Add documents to the local search index. Only new or changed files are read."""
    try:
        roots = [inside(path, _roots())] if path else _roots()
    except OutsideRoots as e:
        return {"error": str(e)}
    result = _ingest(roots, rebuild and scope() is None)  # a scoped agent never wipes the shared index
    if result.get("busy"):
        result["note"] = "Another ingest is running. Search already finds the files it has finished."
    return result


def _ensure_indexed(roots: list[Path]) -> None:
    """Unscoped: index once when empty. Scoped: bring this agent's files up to date once per process.
    While the zip ingest runs, this skips and search sees the files finished so far."""
    global _scope_indexed
    _vision_pass()
    if scope() is not None:
        if not _scope_indexed:
            _scope_indexed = not _ingest(roots).get("busy")
        return
    with doc_index.opened() as db:
        empty = not db.execute("SELECT 1 FROM files LIMIT 1").fetchone()
    if empty:
        _ingest(roots)


def _waiting(paths: list[str] | None = None) -> dict[str, int]:
    """Pages still waiting for the vision pass, per document path."""
    with doc_index.opened() as db:
        rows = db.execute("SELECT path, count(*) FROM vision WHERE status IN ('pending', 'working') GROUP BY path")
        return {p: n for p, n in rows if paths is None or p in paths}


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def local_search(
    query: Annotated[str, Field(min_length=1, description="Words to look for")],
    top_k: Annotated[int, Field(ge=1, le=10)] = 5,
) -> dict:
    """Search the user's indexed documents by keyword, best match first. Each result has the
    document's title, the section heading the text sits under, and where it is (page, slide,
    or sheet), so you can cite it."""
    words = re.findall(r"\w+", query)
    if not words:
        return {"results": []}
    roots = _roots()
    _ensure_indexed(roots)
    match = doc_index.match_query(query)
    where, args = _in_scope_sql([r.resolve() for r in roots]) if scope() is not None else ("1", [])
    with doc_index.opened() as db:
        rows = db.execute(
            f"SELECT path, title, section, loc, source, text, bm25(chunks) FROM chunks "
            f"WHERE chunks MATCH ? AND ({where}) ORDER BY bm25(chunks) LIMIT ?",
            (match, *args, top_k * doc_index.SEARCH_POOL),
        ).fetchall()
    rows = doc_index.one_per_place(rows, lambda r: (r[0], r[3]), top_k)
    lowered = {w.lower() for w in words}
    results = []
    for p, title, section, loc, source, t, s in rows:
        text = snippet(t, lowered)
        hit = {"path": _shown(Path(p)), "title": title, "section": section_at(t, text, section), "loc": loc,
               "text": text, "score": round(-s, 3)}  # fmt: skip
        if source == "vision":
            hit["read_from"] = "page image"
        results.append(hit)
    out: dict = {"results": results}
    if waiting := _waiting_in_scope(roots):
        out["pages_waiting_for_vision"] = waiting
        if _vision_pass() is not None:
            vision.VisionPass.bump(sorted({p for p, *_ in rows}))
    return out


def _waiting_in_scope(roots: list[Path]) -> int:
    resolved = [str(r.resolve()) for r in roots]
    return sum(n for p, n in _waiting().items() if any(p == r or p.startswith(r + os.sep) for r in resolved))


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def list_documents() -> dict:
    """List the documents you can search and read, with their sizes. A PDF or deck gives its pages
    or slides; a table gives the row count, the columns, the pages, and the first and last rows,
    so you can tell which end holds the latest entries."""
    docs = []
    waiting = _waiting()
    for root in _roots():
        for p in files_under(root):
            entry = {"path": _shown(p.resolve()), "kb": round(p.stat().st_size / 1024, 1)}
            kind = p.suffix.lower()
            if kind == ".csv" and len(docs) < TABLES_DESCRIBED:
                entry.update(_table_shape(p))
            elif kind in PAGED_TYPES and len(docs) < 200:
                try:
                    entry["pages" if kind == ".pdf" else "slides"] = page_count(p)
                except Exception:  # noqa: BLE001, a bad file still gets listed
                    pass
            if n := waiting.get(str(p.resolve())):
                entry["pages_waiting_for_vision"] = n
            docs.append(entry)
    return {"documents": docs[:200], "total": len(docs)}


def _table_shape(path: Path) -> dict:
    try:
        text = path.read_text(errors="replace")
    except Exception:  # noqa: BLE001, a bad file still gets listed
        return {}
    rows = csv_rows(text)
    header = next(csv.reader(io.StringIO(text)), [])
    if not rows:
        return {"rows": 0, "columns": header}
    return {
        "rows": len(rows),
        "columns": header,
        "pages": max(1, -(-len("\n".join(rows)) // READ_CHARS)),
        "first_row": rows[0][:ROW_PREVIEW_CHARS],
        "last_row": rows[-1][:ROW_PREVIEW_CHARS],
    }


def _in_scope(path: str) -> bool:
    roots = [str(r.resolve()) for r in _roots()]
    return any(path == r or path.startswith(r + os.sep) for r in roots)


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def list_tables() -> dict:
    """List the tables in your documents (CSV files, spreadsheet sheets, and tables in Word files
    and slides) as SQL tables, with their columns, row counts, and three sample rows. Call it
    before query_table, to see the table and column names and how values are written."""
    _ensure_indexed(_roots())
    tables = doc_tables.catalog(_in_scope)
    for t in tables:
        t["path"] = _shown(Path(t["path"]))
    return {"tables": tables}


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def query_table(
    sql: Annotated[str, Field(min_length=1, max_length=4000, description="One SQLite SELECT over tables from list_tables")],
) -> dict:
    """Run one read-only SQLite SELECT over the document tables, for counts, sums, averages,
    filters, and the largest or smallest values. Returns up to 200 rows and the files and sheets
    it read, so you can cite them."""
    _ensure_indexed(_roots())
    try:
        out = doc_tables.query(sql, _in_scope)
    except doc_tables.QueryRefused as e:
        return {"error": str(e)}
    for s in out["sources"]:
        s["path"] = _shown(Path(s["path"]))
    return out


def _unit_text(target: Path, unit: Unit) -> tuple[str, str | None]:
    """A unit's text, with what the vision pass read when the unit is a picture."""
    if not unit.visual:
        return unit.text, None
    vp = _vision_pass()
    seen = vision.VisionPass.indexed(str(target), unit.loc)
    if seen is None and vp is not None:
        seen = vp.read_now(str(target), unit.loc)
    if seen:
        return (unit.text + "\n" + seen).strip(), "page image"
    note = NO_TEXT if vp is None or vp.refused else "This page is a picture, and the vision pass could not read it yet."
    return unit.text, note


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def read_document(
    path: Annotated[str, Field(min_length=1, description="The document, as list_documents names it")],
    page: Annotated[int, Field(ge=1, description="The page of a PDF, the slide of a deck, or the page of "
                                                 "text for other long documents")] = 1,  # fmt: skip
    sheet: Annotated[str | None, Field(description="The sheet of a spreadsheet; the first if empty")] = None,
) -> dict:
    """Read a document a page at a time. For a PDF or a deck, page is the real page or slide
    number, so you can cite it. Use it for short files, to count or compare rows, and for the
    latest or earliest entries of a table: list_documents shows which end is newest, so read page
    1 or the last page instead of searching for dates."""
    try:
        target = _find(path)
    except OutsideRoots as e:
        return {"error": str(e)}
    if not target.is_file():
        return {"error": f"no document at {path}"}
    kind = target.suffix.lower()
    if kind in PAGED_TYPES:
        pages = page_count(target)
        if page > pages:
            return {"error": f"{_shown(target)} has {pages} {'pages' if kind == '.pdf' else 'slides'}"}
        unit = extract_unit(target, page)
        text, note = _unit_text(target, unit)
        out = {"path": _shown(target), "loc": unit.loc, "page": page, "pages": pages, "text": text[:READ_CHARS]}
        if note:
            out["read_from" if note == "page image" else "note"] = note
        return out
    units = extract_units(target)
    loc = ""
    if kind == ".xlsx":
        names = [u.loc.removeprefix("sheet ") for u in units]
        chosen = next((u for u in units if sheet and u.loc == f"sheet {sheet}"), None if sheet else units[0])
        if chosen is None:
            return {"error": f"no sheet {sheet}; the sheets are {', '.join(names)}"}
        text, loc = chosen.text, chosen.loc
    elif len(units) == 1 and units[0].visual:  # an image file
        text, note = _unit_text(target, units[0])
        return {"path": _shown(target), "page": 1, "pages": 1, "text": text[:READ_CHARS],
                **({"read_from" if note == "page image" else "note": note} if note else {})}  # fmt: skip
    else:
        text = "\n".join(u.text for u in units)
    if kind == ".csv":
        text = "\n".join(csv_rows(text))
    pages = max(1, -(-len(text) // READ_CHARS))
    start = (page - 1) * READ_CHARS
    out = {"path": _shown(target), "page": page, "pages": pages, "text": text[start : start + READ_CHARS]}
    if loc:
        out["loc"] = loc
        out["sheets"] = names
    return out


def _find(path: str) -> Path:
    """A path relative to the documents folder, or a bare file name found under the roots."""
    roots = _roots()
    scoped = scope() is not None
    target = inside(path, [documents_dir(), *roots] if scoped else roots)
    if not target.exists() and "/" not in path:
        for root in roots:
            for p in files_under(root):
                if p.name == path:
                    return p.resolve()
    if scoped and not any(target == r or target.is_relative_to(r) for r in roots):
        raise OutsideRoots(f"{path} is outside this agent's documents")
    return target


def _lines(target: Path) -> Iterator[tuple[str, str]]:
    """Every line of a document with its location, as search_document numbers them."""
    units = extract_units(target)
    if target.suffix.lower() == ".csv":
        yield from (("", row) for row in csv_rows("\n".join(u.text for u in units)))
        return
    seen = vision.VisionPass.indexed_all(str(target)) if any(u.visual for u in units) else {}
    for u in units:
        text = (u.text + "\n" + seen[u.loc]) if u.visual and u.loc in seen else u.text
        yield from ((u.loc, line) for line in text.splitlines())


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def search_document(
    path: Annotated[str, Field(min_length=1, description="The document")],
    mode: Annotated[Literal["pattern", "context"], Field(description="pattern for a regex, context for keywords")] = "context",
    pattern: Annotated[str | None, Field(description="Regular expression, for pattern mode")] = None,
    query: Annotated[str | None, Field(description="Keywords, for context mode")] = None,
    max_matches: Annotated[int, Field(ge=1, le=50)] = 5,
) -> dict:
    """Search inside one document, by regular expression or by keywords. Each match says its page,
    slide, or sheet when the document has them."""
    try:
        target = _find(path)
    except OutsideRoots as e:
        return {"error": str(e)}
    if not target.is_file():
        return {"error": f"no document at {path}"}
    lines = list(_lines(target))
    if mode == "pattern":
        if not pattern:
            return {"error": "pattern mode needs a pattern"}
        try:
            rule = re.compile(pattern, re.I)
        except re.error as e:
            return {"error": f"bad pattern: {e}"}
        hits = [{"line": n, "text": line.strip()[:SNIPPET_CHARS], **({"loc": loc} if loc else {})}
                for n, (loc, line) in enumerate(lines, 1) if rule.search(line)]  # fmt: skip
        return {"matches": hits[:max_matches], "total": len(hits)}
    words = {w.lower() for w in re.findall(r"\w+", query or "")}
    if not words:
        return {"error": "context mode needs a query"}
    by_loc: dict[str, list[str]] = {}
    for loc, line in lines:
        by_loc.setdefault(loc, []).append(line)
    scored = []
    for loc, unit_lines in by_loc.items():
        for section in doc_index.chunks("\n".join(unit_lines)):
            found = re.findall(r"\w+", section.lower())
            if score := sum(found.count(w) for w in words):
                scored.append((score, loc, section))
    scored.sort(key=lambda s: -s[0])
    return {"matches": [{"text": snippet(s, words), "score": n, **({"loc": loc} if loc else {})}
                        for n, loc, s in scored[:max_matches]], "total": len(scored)}  # fmt: skip


if __name__ == "__main__":
    serve(mcp)
