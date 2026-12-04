"""The local document index and its fast pass (ADR-021, ADR-050, ADR-052).

The index is SQLite FTS5 at $ME3_DATA_DIR/docs_index.db. Every chunk knows its document, title,
section heading, and location (page, slide, or sheet), and whether its text came from the file or
from the vision pass. Chunks never cross a page or slide, so a location is exact.

The fast pass reads files locally with no API calls. Parse processes read them cheapest first;
this process alone writes, because SQLite has one writer, and commits each file on its own, so
search finds a file as soon as it is in. Pages that are pictures with no text go into the
``vision`` table for servers/vision.py.

    uv run python -m servers.doc_index --zip docs.zip [--name me4] [--procs 3]
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import io
import json
import multiprocessing
import os
import re
import sqlite3
import time
import zipfile
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from servers import doc_tables
from servers.common import data_dir, documents_dir
from servers.documents import DOCUMENT_TYPES, IMAGE_TYPES, Unit, extract_units

SCHEMA_VERSION = "3"  # 2: locations, sources, the vision queue (ADR-052); 3: the file hash on vision rows
CHUNK_CHARS = 1600
IN_FLIGHT_PER_PROC = 2  # parsed files waiting for the writer, per parse process
OVERLAP_CHARS = 200
HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
PARSE_PROCESSES = 3
MAX_ZIP_BYTES = 4 * 1024**3  # unpacked; the ME4 zip is about 1 GB
PROGRESS_EVERY_S = 0.5
# Cheapest first, so a question asked during ingest finds the prose already in.
ORDER = {".md": 0, ".txt": 0, ".docx": 1, ".pptx": 1, ".pdf": 2, ".csv": 3, ".xlsx": 3}


# Question words that carry no topic. Dropping them put the right place first for 45 of 70
# gold questions instead of 42 (bench.retrieval_bench, Dec 3, 2026).
QUERY_STOP = frozenset(
    "a an the of in on at to for by with from and or is are was were be been what which who whom whose how "
    "many much does do did according per its it this that these those as into than then there their s".split()
)


def match_query(query: str) -> str | None:
    """The FTS5 MATCH text for a search: the topic words, each quoted so words like NOT are not
    operators, joined by OR. Stop words are dropped unless nothing else is left."""
    words = re.findall(r"\w+", query)
    topic = [w for w in words if w.lower() not in QUERY_STOP] or words
    return " OR ".join(f'"{w}"' for w in topic) or None


SEARCH_POOL = 4  # local_search reads this many times top_k candidates before keeping one per place


def one_per_place(rows, path_loc, k: int | None = None) -> list:
    """Rows in order, keeping the first for each page, slide, or sheet of a file, so one page
    split into several chunks does not fill every slot. Rows with no place are all kept."""
    seen, out = set(), []
    for row in rows:
        path, loc = path_loc(row)
        if loc:
            if (path, loc) in seen:
                continue
            seen.add((path, loc))
        out.append(row)
        if k is not None and len(out) == k:
            break
    return out


def index_path() -> Path:
    return data_dir() / "docs_index.db"


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(index_path(), timeout=30)
    db.execute("PRAGMA journal_mode=WAL")  # readers keep searching while the fast pass writes
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    version = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
    if not version or version[0] != SCHEMA_VERSION:  # an older index: build it again
        for table in ("chunks", "files", "vision"):
            db.execute(f"DROP TABLE IF EXISTS {table}")
        db.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
    db.execute("CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER, status TEXT)")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(path UNINDEXED, title UNINDEXED, "
               "section UNINDEXED, loc UNINDEXED, source UNINDEXED, text, tokenize = 'porter unicode61')")  # fmt: skip
    db.execute("CREATE TABLE IF NOT EXISTS vision (path TEXT, loc TEXT, status TEXT, priority INTEGER DEFAULT 0, "
               "attempts INTEGER DEFAULT 0, sha TEXT, PRIMARY KEY (path, loc))")  # fmt: skip
    db.commit()
    return db


@contextmanager
def opened() -> Iterator[sqlite3.Connection]:
    db = connect()
    try:
        with db:
            yield db
    finally:
        db.close()


# Chunking


def csv_rows(text: str) -> list[str]:
    """One line per row, each with its column names, so a chunk still makes sense on its own."""
    reader = csv.reader(io.StringIO(text))
    header = next(reader, [])
    return ["; ".join(f"{h}: {v}" for h, v in zip(header, row) if v) for row in reader if any(row)]


def line_chunks(lines: list[str]) -> Iterator[str]:
    """Whole lines up to CHUNK_CHARS, so no row is cut in two."""
    chunk: list[str] = []
    size = 0
    for line in lines:
        if chunk and size + len(line) > CHUNK_CHARS:
            yield "\n".join(chunk)
            chunk, size = [], 0
        chunk.append(line)
        size += len(line) + 1
    if chunk:
        yield "\n".join(chunk)


def chunks(text: str) -> Iterator[str]:
    step = CHUNK_CHARS - OVERLAP_CHARS
    for start in range(0, max(len(text) - OVERLAP_CHARS, 1), step):
        yield text[start : start + CHUNK_CHARS]


def doc_title(path: Path, text: str) -> str:
    """The document's first heading, or its file name in plain words."""
    first = HEADING.search(text[:CHUNK_CHARS]) if path.suffix.lower() != ".csv" else None
    return first.group(1) if first else path.stem.replace("_", " ").replace("-", " ").capitalize()


def text_chunks(text: str, before: str = "") -> Iterator[tuple[str, str]]:
    """Each chunk with the heading it sits under: the last one at or just before its start."""
    headings = [(m.start(), m.group(1)) for m in HEADING.finditer(text)]
    step = CHUNK_CHARS - OVERLAP_CHARS
    for i, chunk in enumerate(chunks(text)):
        above = [name for at, name in headings if at <= i * step + OVERLAP_CHARS]
        yield (above[-1] if above else before), chunk


def unit_chunks(path: Path, units: list[Unit]) -> Iterator[tuple[str, str, str]]:
    """(location, section, text) for every chunk. A heading carries over to the next page."""
    if path.suffix.lower() == ".csv":
        if units:
            yield from (("", "", c) for c in line_chunks(csv_rows(units[0].text)))
        yield from (("", "", u.text) for u in units[1:] if u.text.strip())  # a large CSV's note
        return
    section = ""
    for u in units:
        if not u.text.strip():
            continue
        for section, c in text_chunks(u.text, section):
            yield u.loc, section, c
        if found := HEADING.findall(u.text):
            section = found[-1]


# Writing


def files_under(root: Path) -> Iterator[Path]:
    paths = [root] if root.is_file() else sorted(root.rglob("*"))
    for p in paths:
        hidden = any(part.startswith(".") for part in p.relative_to(root).parts) if p != root else False
        if p.is_file() and p.suffix.lower() in DOCUMENT_TYPES and not hidden:
            yield p


def queue_order(paths: list[Path]) -> list[Path]:
    return sorted(paths, key=lambda p: (ORDER.get(p.suffix.lower(), 4 if p.suffix.lower() in IMAGE_TYPES else 0),
                                        p.stat().st_size, str(p)))  # fmt: skip


def forget(db: sqlite3.Connection, key: str) -> None:
    doc_tables.forget_file(key)
    db.execute("DELETE FROM chunks WHERE path = ?", (key,))
    db.execute("DELETE FROM vision WHERE path = ?", (key,))
    db.execute("DELETE FROM files WHERE path = ?", (key,))


def write_file(db: sqlite3.Connection, path: Path, units: list[Unit] | None) -> None:
    """Replace one file's chunks and vision rows. ``None`` records a file that could not be read."""
    key, stat = str(path), path.stat()
    # Only a file indexed before has chunks to drop. The chunks table cannot index its path, so a
    # delete scans the whole index: 12 s a file at 3 GB, which made a 1 GB zip take 49 min (Dec 2).
    if db.execute("SELECT 1 FROM files WHERE path = ?", (key,)).fetchone():
        forget(db, key)
    if units is None:
        db.execute("INSERT INTO files VALUES (?, ?, ?, 'failed')", (key, stat.st_mtime, stat.st_size))
        return
    title = doc_title(path, next((u.text for u in units if u.text.strip()), ""))
    db.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, 'file', ?)",
                   ((key, title, section, loc, c) for loc, section, c in unit_chunks(path, units)))  # fmt: skip
    if visual := [u for u in units if u.visual]:
        sha = file_sha(path)
        seen = cached_reads(sha)
        for u in visual:
            done = u.loc in seen
            db.execute("INSERT INTO vision (path, loc, status, sha) VALUES (?, ?, ?, ?)",
                       (key, u.loc, "done" if done else "pending", sha))  # fmt: skip
            if done:
                db.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, 'vision', ?)",
                               ((key, title, section, u.loc, c) for section, c in text_chunks(seen[u.loc])))  # fmt: skip
    if tables := [t for u in units for t in u.tables]:
        doc_tables.write_file(path, tables)
    db.execute("INSERT INTO files VALUES (?, ?, ?, 'indexed')", (key, stat.st_mtime, stat.st_size))


def parse(path: str) -> tuple[str, list[Unit] | None]:
    """Runs in a parse process. One bad file must not stop the rest."""
    try:
        return path, extract_units(Path(path))
    except Exception:  # noqa: BLE001
        return path, None


# What the vision pass read, kept apart from the index so a rebuild never pays for a page twice


def cache_connect() -> sqlite3.Connection:
    db = sqlite3.connect(data_dir() / "vision_cache.db", timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS cache (sha TEXT, loc TEXT, text TEXT, PRIMARY KEY (sha, loc))")
    return db


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def cached_reads(sha: str) -> dict[str, str]:
    db = cache_connect()
    try:
        return dict(db.execute("SELECT loc, text FROM cache WHERE sha = ?", (sha,)).fetchall())
    finally:
        db.close()


def remember_read(sha: str, loc: str, text: str) -> None:
    db = cache_connect()
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO cache VALUES (?, ?, ?)", (sha, loc, text))
    finally:
        db.close()


# The fast pass


@contextmanager
def ingest_lock(wait: bool) -> Iterator[bool]:
    """One fast pass at a time across processes: the zip command and every docs server."""
    with open(data_dir() / "docs_ingest.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def write_progress(**fields) -> None:
    """The face reads this file for its progress line (ADR-052)."""
    p = data_dir() / "ingest_progress.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({**fields, "updated": time.time()}))
    tmp.replace(p)


def vision_waiting(db: sqlite3.Connection) -> int:
    return db.execute("SELECT count(*) FROM vision WHERE status IN ('pending', 'working')").fetchone()[0]


def fast_pass(roots: list[Path], rebuild: bool = False, procs: int = PARSE_PROCESSES, wait: bool = True,
              on_file: Callable[[int, int], None] | None = None) -> dict:  # fmt: skip
    """Index new and changed files under the roots, and drop the ones that are gone."""
    with ingest_lock(wait) as got:
        if not got:
            return {"busy": True, "indexed": 0, "unchanged": 0, "failed": [], "total_files": None}
        return _fast_pass(roots, rebuild, procs, on_file)


def _fast_pass(roots: list[Path], rebuild: bool, procs: int, on_file) -> dict:
    roots = [r.resolve() for r in roots]  # one key per file, whichever way ME3_DATA_DIR was written
    with opened() as db:
        if rebuild:
            for table in ("files", "chunks", "vision"):
                db.execute(f"DELETE FROM {table}")
            doc_tables.tables_path().unlink(missing_ok=True)
        known = {p: (m, s) for p, m, s in db.execute("SELECT path, mtime, size FROM files")}
        todo, unchanged, seen = [], 0, set()
        for root in roots:
            for p in files_under(root):
                stat, seen_key = p.stat(), str(p)
                seen.add(seen_key)
                if known.get(seen_key) == (stat.st_mtime, stat.st_size):
                    unchanged += 1
                else:
                    todo.append(p)
        under = [str(r) for r in roots]
        for key in known:  # gone from disk, inside the roots this pass looked at
            if key not in seen and not Path(key).exists() and any(key == r or key.startswith(r + os.sep) for r in under):
                forget(db, key)
    todo = queue_order(todo)
    done, failed = 0, []
    progress_at = 0.0

    def finished(db: sqlite3.Connection, path: str, units: list[Unit] | None) -> None:
        nonlocal done, progress_at
        with db:
            write_file(db, Path(path), units)
        done += 1
        if units is None:
            failed.append(Path(path).name)
        if on_file:
            on_file(done, len(todo))
        if time.monotonic() - progress_at > PROGRESS_EVERY_S or done == len(todo):
            progress_at = time.monotonic()
            write_progress(running=done < len(todo), files_done=done, files_total=len(todo),
                           vision_waiting=vision_waiting(db))  # fmt: skip

    db = connect()
    try:
        if procs > 1 and len(todo) > 2:
            ctx = multiprocessing.get_context("spawn")  # never fork a process that runs threads
            with ProcessPoolExecutor(procs, mp_context=ctx) as pool:
                # A bounded window: parsers outrun the one writer, so submitting every file at once
                # kept every parsed file in memory (9 GB on a 1 GB zip, Dec 2). Each result is
                # dropped once written, in queue order as far as the window allows.
                pending = iter(todo)
                running = {pool.submit(parse, str(p)) for p in islice(pending, procs * IN_FLIGHT_PER_PROC)}
                while running:
                    ready, running = wait(running, return_when=FIRST_COMPLETED)
                    for fut in ready:
                        finished(db, *fut.result())
                    running |= {pool.submit(parse, str(p)) for p in islice(pending, len(ready))}
        else:
            for p in todo:
                finished(db, *parse(str(p)))
        total = db.execute("SELECT count(*) FROM files").fetchone()[0]
    finally:
        db.close()
    return {"indexed": done - len(failed), "unchanged": unchanged, "failed": failed, "total_files": total}


# Zip intake


class ZipRefused(ValueError):
    """The zip would write outside its folder, or unpacks larger than the limit."""


def unzip(archive: Path, dest: Path, max_bytes: int = MAX_ZIP_BYTES) -> int:
    """Unpack into dest. Refuses paths that leave it and links; skips __MACOSX and hidden files."""
    dest = dest.resolve()
    with zipfile.ZipFile(archive) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        if sum(m.file_size for m in members) > max_bytes:
            raise ZipRefused(f"{archive.name} unpacks to more than {max_bytes / 1024**3:.1f} GB")
        written = 0
        for m in members:
            target = (dest / m.filename).resolve()
            if not target.is_relative_to(dest):
                raise ZipRefused(f"{m.filename} is outside the folder")
            if (m.external_attr >> 16) & 0o170000 == 0o120000:
                raise ZipRefused(f"{m.filename} is a link")
            parts = Path(m.filename).parts
            if parts[0] == "__MACOSX" or any(p.startswith(".") for p in parts):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(target, "wb") as out:
                while block := src.read(1 << 20):
                    out.write(block)
            written += 1
    return written


def archive_folder(folder: Path) -> Path:
    """Move a documents folder aside, so files from an earlier zip cannot mix into a new one.
    The fast pass then drops their index entries, since the files are gone. Nothing is deleted."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = data_dir() / "archive" / f"documents_{folder.name}_{stamp}"
    target.parent.mkdir(parents=True, exist_ok=True)
    folder.rename(target)
    return target


def main() -> None:
    ap = argparse.ArgumentParser(description="Unpack a document zip and run the fast pass (ADR-052).")
    ap.add_argument("--zip", type=Path, help="The zip to unpack into the documents folder")
    ap.add_argument("--name", default="me4", help="Folder under documents, the agent's scope")
    ap.add_argument("--procs", type=int, default=PARSE_PROCESSES)
    ap.add_argument("--rebuild", action="store_true", help="empty the whole index and index every folder again")
    ap.add_argument("--replace", action="store_true",
                    help="move the folder's old files to data/archive before unpacking the zip")
    ap.add_argument("--vision", type=int, nargs="?", const=-1, metavar="PAGES",
                    help="then read waiting pages with the vision stage (all, or the first PAGES); spends money when live")
    args = ap.parse_args()
    folder = documents_dir() / args.name
    t0 = time.monotonic()
    if args.zip:
        if args.replace and folder.exists() and any(folder.iterdir()):
            moved = archive_folder(folder)
            print(f"moved the old {args.name} documents to {moved}", flush=True)
        n = unzip(args.zip, folder)
        print(f"unpacked {n} files into {folder} in {time.monotonic() - t0:.1f} s", flush=True)
    write_progress(running=True, files_done=0, files_total=0, vision_waiting=0)

    def line(done: int, total: int) -> None:
        print(f"\r{done}/{total} files, {time.monotonic() - t0:.1f} s", end="", flush=True)

    # A rebuild empties the whole index, so it indexes every folder again, not only this one.
    roots = [documents_dir()] if args.rebuild else [folder]
    result = fast_pass(roots, rebuild=args.rebuild, procs=args.procs, on_file=line)
    with opened() as db:
        waiting = vision_waiting(db)
    print(f"\n{result} in {time.monotonic() - t0:.1f} s; {waiting} pages wait for the vision pass")
    if args.vision is not None:
        from servers import vision
        from servers.common import ledger, tool_stage

        read = vision.reader()
        if read is None:
            raise SystemExit("the vision stage is off: set ME3_TOOL_STAGES=vision=fake or vision=anthropic")
        with opened() as db:  # pages that failed before get their tries back
            retried = db.execute("UPDATE vision SET status = 'pending', attempts = 0 WHERE status = 'failed'").rowcount
        if retried:
            print(f"{retried} pages that failed before are queued again")
        before, t1 = ledger().spent_today(vision.PROVIDER), time.monotonic()
        vp = vision.VisionPass(read)
        vp.run_until_empty(None if args.vision < 0 else args.vision)
        usd = ledger().spent_today(vision.PROVIDER) - before
        each = f", ${usd / vp.read_ok:.5f} a page" if vp.read_ok else ""
        print(f"vision ({tool_stage('vision')}): read {vp.read_ok} pages in {time.monotonic() - t1:.1f} s "
              f"for ${usd:.4f}{each}; {vp.failures} failed tries"
              + (f", last: {vp.last_error}" if vp.last_error else "") + (f"; stopped: {vp.refused}" if vp.refused else ""))


if __name__ == "__main__":
    main()
