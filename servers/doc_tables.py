"""Tables from the documents as read-only SQL (ADR-053).

The fast pass loads every CSV, xlsx sheet, and docx or pptx table into $ME3_DATA_DIR/doc_tables.db,
one SQL table each, with a ``catalog`` that names its file, location, and original headers.
``query`` runs one SELECT from the model under four guards: the file is opened read-only, an
authorizer allows only reads of the tables in the agent's scope, a progress handler stops a query
after a few seconds, and the result is cut at a row and character limit.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import time
from pathlib import Path

from servers.common import data_dir
from servers.documents import Table

MAX_ROWS = 200
MAX_CHARS = 20_000
TIME_LIMIT_S = 3.0
SAMPLE_ROWS = 3
NUMBER = re.compile(r"^[-+]?\d+(\.\d+)?$")
NOISE = re.compile(r"(?i)^(php|usd|p|\$|₱)\s*|\s*(%|php|pesos?)$")


def tables_path() -> Path:
    return data_dir() / "doc_tables.db"


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(tables_path(), timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE IF NOT EXISTS catalog (name TEXT PRIMARY KEY, path TEXT, loc TEXT, "
               "columns TEXT, headers TEXT, row_count INTEGER)")  # fmt: skip
    return db


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "t"
    return s if s[0].isalpha() else f"t_{s}"


def number(value: str) -> float | int | None:
    """A cell as a number when it reads as one: 1,234,500 or PHP 1,900 or 12%."""
    v = NOISE.sub("", value.strip()).replace(",", "").strip()
    if not NUMBER.match(v):
        return None
    f = float(v)
    return int(f) if f.is_integer() and "." not in v else f


def column_types(rows: list[list[str]], width: int) -> list[str]:
    types = []
    for i in range(width):
        values = [r[i] for r in rows if r[i].strip()]
        parsed = [number(v) for v in values]
        if values and all(p is not None for p in parsed):
            types.append("INTEGER" if all(isinstance(p, int) for p in parsed) else "REAL")
        else:
            types.append("TEXT")
    return types


def forget(db: sqlite3.Connection, path: str) -> None:
    for (name,) in db.execute("SELECT name FROM catalog WHERE path = ?", (path,)).fetchall():
        db.execute(f'DROP TABLE IF EXISTS "{name}"')
    db.execute("DELETE FROM catalog WHERE path = ?", (path,))


def _free_name(db: sqlite3.Connection, base: str) -> str:
    name, n = base, 2
    while db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone():
        name, n = f"{base}_{n}", n + 1
    return name


def write_file(path: Path, tables: list[Table]) -> list[str]:
    """Replace one file's tables. Returns the SQL names."""
    db = connect()
    names = []
    try:
        with db:
            forget(db, str(path))
            for t in tables:
                base = slug(path.stem + ("_" + t.loc.removeprefix("sheet ") if t.loc else ""))
                name = _free_name(db, base)
                cols, seen = [], set()
                for i, h in enumerate(t.header):
                    c = slug(h) if h.strip() else f"column_{i + 1}"
                    while c in seen:
                        c += "_2"
                    seen.add(c)
                    cols.append(c)
                types = column_types(t.rows, len(cols))
                db.execute(f'CREATE TABLE "{name}" ({", ".join(f"{c} {ty}" for c, ty in zip(cols, types))})')
                counted = [0]
                rows = (_cells(r, types, counted) for r in (_stream(t.source, len(cols)) if t.source else t.rows))
                db.executemany(f'INSERT INTO "{name}" VALUES ({", ".join("?" * len(cols))})', rows)
                db.execute("INSERT INTO catalog VALUES (?, ?, ?, ?, ?, ?)",
                           (name, str(path), t.loc, json.dumps(cols), json.dumps(t.header), counted[0]))  # fmt: skip
                names.append(name)
    finally:
        db.close()
    return names


def _cells(row: list[str], types: list[str], counted: list[int]) -> list:
    counted[0] += 1
    out = []
    for v, ty in zip(row, types):
        if not v.strip():
            out.append(None)
        elif ty == "TEXT":
            out.append(v)
        else:  # a typed column keeps a stray word as text rather than losing it
            n = number(v)
            out.append(v if n is None else n)
    return out


def _stream(source: str, width: int):
    """Every data row of a large CSV, one at a time, so memory stays flat (ADR-053)."""
    with open(source, newline="", errors="replace") as fh:
        reader = csv.reader(fh)
        next(reader, None)
        for r in reader:
            cells = [c.strip() for c in r]
            if any(cells):
                yield (cells + [""] * width)[:width]


def forget_file(path: str) -> None:
    if not tables_path().exists():
        return
    db = connect()
    try:
        with db:
            forget(db, path)
    finally:
        db.close()


def catalog(in_scope) -> list[dict]:
    """The tables whose file passes ``in_scope(path)``, with sample rows."""
    if not tables_path().exists():
        return []
    db = _open_read_only()
    try:
        out = []
        for name, path, loc, cols, headers, n in db.execute("SELECT * FROM catalog ORDER BY path, name"):
            if not in_scope(path):
                continue
            sample = db.execute(f'SELECT * FROM "{name}" LIMIT {SAMPLE_ROWS}').fetchall()
            types = [r[2] for r in db.execute(f'PRAGMA table_info("{name}")')]
            out.append({"table": name, "path": path, "loc": loc, "rows": n,
                        "columns": [{"name": c, "type": t, "header": h}
                                    for c, t, h in zip(json.loads(cols), types, json.loads(headers))],
                        "sample": [list(r) for r in sample]})  # fmt: skip
        return out
    finally:
        db.close()


def _open_read_only() -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{tables_path()}?mode=ro", uri=True, timeout=30)
    db.execute("PRAGMA query_only = ON")
    return db


class QueryRefused(ValueError):
    """The SQL is not one read of tables in scope, or it ran too long."""


# ORDER BY <one term> [ASC|DESC] LIMIT n at the end, the shape of "the best seller" (ADR-059).
TOP_N = re.compile(r"\border\s+by\s+([\w\".]+)(?:\s+(?:asc|desc))?\s+limit\s+(\d+)\s*;?\s*$", re.I | re.S)


def _tie_at_limit(sql: str, columns: list[str], rows: list[list], extra: list | None) -> dict | None:
    """The row just past the LIMIT, when it has the same ordering value as the last row kept: the
    LIMIT then hides a tie. On Dec 4 "LIMIT 1" named one best seller of two at 173 units."""
    m = TOP_N.search(sql)
    if not m or extra is None or not rows:
        return None
    key = m.group(1).split(".")[-1].strip('"')
    if key not in columns:
        return None
    i = columns.index(key)
    if extra[i] is None or extra[i] != rows[-1][i]:
        return None
    return {"column": key, "value": rows[-1][i],
            "note": f"more rows than the LIMIT have {key} = {rows[-1][i]}, so this is a tie: "
                    f"query again with WHERE {key} = {rows[-1][i]!r} and name every tied row"}  # fmt: skip


def _plus_one(sql: str) -> str:
    """The same query with one more row past its LIMIT, to see a tie."""
    m = TOP_N.search(sql)
    if not m:
        return sql
    return sql[: m.start(2)] + str(int(m.group(2)) + 1) + sql[m.end(2):]


def query(sql: str, in_scope, *, max_rows: int = MAX_ROWS, max_chars: int | None = MAX_CHARS) -> dict:
    """Run one SELECT over the tables in scope. Returns columns, rows, and the sources read.
    export_table passes higher limits, as its rows go to a file and not into the prompt."""
    if not tables_path().exists():
        raise QueryRefused("no tables have been loaded yet")
    db = _open_read_only()
    try:
        allowed = {name: (path, loc) for name, path, loc in db.execute("SELECT name, path, loc FROM catalog")
                   if in_scope(path)}  # fmt: skip
        real = {name for (name,) in db.execute("SELECT name FROM sqlite_master")} | {"catalog"}
        touched: set[str] = set()

        def authorize(action, arg1, arg2, _db, _trigger):
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                if arg1 in allowed:
                    touched.add(arg1)
                    return sqlite3.SQLITE_OK
                if arg1 in ("sqlite_master", "sqlite_schema") or arg1 is None:
                    return sqlite3.SQLITE_IGNORE
                if arg1 not in real:
                    return sqlite3.SQLITE_OK  # a name from WITH, not a stored table
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_DENY

        deadline = time.monotonic() + TIME_LIMIT_S
        db.set_authorizer(authorize)
        db.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        try:
            top_n = TOP_N.search(sql)
            limit = int(top_n.group(2)) if top_n else None
            cur = db.execute(_plus_one(sql) if limit is not None and limit < max_rows else sql)
            rows = cur.fetchmany(max_rows + 1)
        except sqlite3.ProgrammingError as e:
            raise QueryRefused(str(e)) from None
        except sqlite3.DatabaseError as e:
            msg = str(e)
            if "interrupted" in msg:
                msg = f"the query ran longer than {TIME_LIMIT_S:.0f} seconds"
            elif "prohibited" in msg:
                msg = "that table is not in this agent's tables; call list_tables"
            elif "not authorized" in msg:
                msg = "only a SELECT over the tables listed by list_tables is allowed"
            raise QueryRefused(msg) from None
        columns = [d[0] for d in cur.description or []]
        extra = None
        if limit is not None and limit < max_rows and len(rows) > limit:
            extra, rows = list(rows[limit]), rows[:limit]
        truncated = len(rows) > max_rows
        rows = [list(r) for r in rows[:max_rows]]
        while max_chars and rows and len(json.dumps(rows, default=str)) > max_chars:
            rows = rows[: len(rows) // 2]
            truncated = True
        out = {"columns": columns, "rows": rows, "truncated": truncated,
               "sources": [{"table": t, "path": allowed[t][0], "loc": allowed[t][1]} for t in sorted(touched)]}  # fmt: skip
        if tie := _tie_at_limit(sql, columns, rows, extra):
            out["tie_at_limit"] = tie
        return out
    finally:
        db.close()
