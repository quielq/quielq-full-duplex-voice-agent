"""Workspace MCP server: files, shell, and long-running services in one folder (ADR-021).

Files are real and stay inside $ME3_DATA_DIR/workspace; reads may also use the documents folder.
``bash``, ``serve``, and ``open_in_browser`` are mocks unless ME3_WORKSPACE_LIVE=1, and
``send_file`` is always a mock. ``export_pdf`` prints a page with headless Chromium and no network,
and is a mock unless ME3_WORKSPACE_LIVE=1 (ADR-062). ``open_in_browser`` leaves the sandbox (ADR-026): it runs no
command text, only the system opener on one HTML file. ``publish_site`` is the other way out
(ADR-049): the server itself, never a command, sends one folder's web files to one GitHub Pages
repo, and it is a mock unless ME3_TOOL_STAGES=pages=github. ``open_published_site`` opens a site
this server published, by its name: it never takes an address. ``open_served_page`` opens a
page from a service ``serve`` started, by the service's name, on the port the server gave it, and
only while that service is the one listening there (ADR-057). Live commands pass servers/command_policy.py (ADR-034) and then run in servers/sandbox.py (ADR-024):
with no sandbox on the machine, nothing runs.
"""

from __future__ import annotations

import atexit
import base64
import contextlib
import fnmatch
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from html.parser import HTMLParser
from pathlib import Path, PurePath
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

import httpx
from fastmcp import FastMCP
from loguru import logger
from pydantic import Field

from bench.cost_ledger import SpendRefused
from servers.common import (OutsideRoots, ToolCallLog, data_dir, doc_scope, documents_dir, inside, ledger, price,
                            serve as serve_mcp, tool_stage, workspace_dir)  # fmt: skip
from servers.documents import extract_text
from servers.sandbox import SAFE_PATH, NoSandbox, wrap
from servers.xlsx_recalc import computed_copies
from servers.command_policy import REFUSE, check

mcp = FastMCP("workspace", instructions="Read, write, and run things in the agent's workspace folder.")
mcp.add_middleware(ToolCallLog("workspace"))

MAX_CHARS = 4000
BASH_TIMEOUT_S = 25   # under the policy timeout, so the server reports it and kills the command
MAX_SCAN_BYTES = 2_000_000
MAX_SEND_BYTES = 10_000_000
ENV_ALLOWED = ("LANG", "LC_ALL", "TERM")
BROWSER_FILES = (".html", ".htm")
OPEN_FILES = (*BROWSER_FILES, ".pdf")   # open_in_browser may also show a PDF export_pdf made (ADR-062)
BROWSER_ENV = ("HOME", "USER", "LANG", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
# The opener counts as done unless it fails within this time. xdg-open can stay open for as long
# as the browser it started, so waiting for it to exit reported a page that was open as a failure.
OPENER_WAIT_S = 2.0
# publish_site (ADR-049): web files only, small sites only, one repo named in .env.
PAGES_FILES = frozenset(".html .htm .css .js .mjs .json .txt .xml .svg .png .jpg .jpeg .gif .webp .ico "
                        ".woff .woff2 .ttf .otf .webmanifest .map .pdf .csv .xlsx".split())  # fmt: skip
PAGES_MAX_FILE_BYTES = 10_000_000
PAGES_MAX_SITE_BYTES = 25_000_000
PAGES_MAX_FILES = 200
PAGES_SITE_NAME = r"^[a-z0-9][a-z0-9-]{0,39}$"
PAGES_REPO_NAME = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
PAGES_TIMEOUT_S = 12   # each request; the policy timeout covers the whole publish
PAGES_PROVIDER = "github_pages"
GITHUB_API = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"   # supported until March 10, 2028 (docs.github.com, API versions)
# open_published_site (ADR-049): GitHub Pages builds for about a minute, so wait a little for the page.
SERVED_PAGE = re.compile(r"^(?!/)(?!.*\.\.)[\w./-]{0,200}$")  # a path on the service, never an address
SERVE_READY_S = 4.0   # how long serve waits for a new job to listen or fail, under the policy timeout
SERVE_POLL_S = 0.1
LOG_TAIL_LINES = 15
SITE_UP_WAIT_S = 3.0
SITE_UP_TIMEOUT_S = 3.0
# One deadline for the whole wait, so the wait plus the opener stays under the policy's 30 s.
# Six tries had no deadline and could take about 41 s: the policy reported a failure and the
# server opened the page anyway (ADR-060).
SITE_UP_BUDGET_S = 18.0


def _live() -> bool:
    return os.environ.get("ME3_WORKSPACE_LIVE") == "1"


def _documents() -> list[Path]:
    """The documents this server may read: all of them, or a scoped agent's own (ADR-056)."""
    return doc_scope() or [documents_dir()]


def _readable() -> list[Path]:
    return [workspace_dir(), *_documents()]


def _command_env() -> dict[str, str]:
    """Only what a shell needs, so no secret in the server's environment reaches a command."""
    env = {k: os.environ[k] for k in ENV_ALLOWED if k in os.environ}
    tmp = workspace_dir() / ".tmp"
    tmp.mkdir(exist_ok=True)
    # $DOCUMENTS is the documents folder, read-only, so a script can open a document by the path
    # the document tools give, such as $DOCUMENTS/me4/data/shipments.csv (ADR-057).
    return env | {"HOME": str(workspace_dir()), "PATH": SAFE_PATH, "TMPDIR": str(tmp),
                  "DOCUMENTS": str(documents_dir().resolve())}


def _sandboxed(command: str, network: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> list[str]:
    """The argv for a live command. Refuses by raising, so no path runs one unchecked."""
    decision = check(command)
    if decision.verdict == REFUSE:
        raise NoSandbox(decision.reason)
    return wrap(["/bin/bash", "-c", command], workspace_dir(), _documents(), env or _command_env(), network, cwd,
                _computed_copies())


def _computed_copies() -> list[tuple[Path, Path]]:
    """Workbooks LibreOffice computed at ingest, to read in place of their originals (ADR-058).
    A failure here never stops a command: it reads the originals, as before."""
    try:
        return computed_copies(_documents())
    except Exception as e:  # noqa: BLE001
        logger.warning(f"computed workbook copies unavailable: {type(e).__name__}")
        return []


def _mock(tool: str, **fields) -> dict:
    with open(data_dir() / "workspace_mock.jsonl", "a") as f:
        f.write(json.dumps({"ts": time.time(), "tool": tool, **fields}) + "\n")
    return {"mock": True, "ran": False, "note": "Nothing ran. This tool is a mock until it is switched on."}


def _clip(text: str) -> str:
    return text if len(text) <= MAX_CHARS else text[-MAX_CHARS:]  # the end of output is what matters


def _keep_deleted(command: str, folder: Path) -> list[str]:
    """Copy what a command's rm or rmdir would delete into .versions first (ADR-034). Globs are
    matched the way the shell would, from the command's folder, and only inside the workspace."""
    root, kept = workspace_dir().resolve(), []
    for pattern in check(command).deletes:
        for match in sorted(folder.glob(pattern)) if any(c in pattern for c in "*?[") else [folder / pattern]:
            if match.is_symlink():  # rm removes the link, not what it points at
                continue
            if match.name.startswith(".") and not PurePath(pattern).name.startswith("."):
                continue  # the shell's * skips hidden names, so rm does too
            try:
                target = inside(str(match), [root])
            except OutsideRoots:
                continue
            if not target.exists() or target == root or ".versions" in target.relative_to(root).parts:
                continue
            copy = root / ".versions" / f"{time.time_ns()}-{target.name}"
            copy.parent.mkdir(exist_ok=True)
            if target.is_dir():
                shutil.copytree(target, copy, symlinks=True)
            else:
                shutil.copy2(target, copy)
            kept.append(str(copy.relative_to(root)))
    return kept


def _keep_version(target: Path) -> str | None:
    """Copy a file about to change, since writes run with no undo window (ADR-028)."""
    if not target.is_file():
        return None
    folder = workspace_dir() / ".versions"
    folder.mkdir(exist_ok=True)
    copy = folder / f"{time.time_ns()}-{target.name}"
    shutil.copyfile(target, copy)
    return str(copy.relative_to(workspace_dir()))


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def read_file(
    path: Annotated[str, Field(min_length=1, description="File path, relative to the workspace")],
    max_chars: Annotated[int, Field(ge=1, le=20000)] = MAX_CHARS,
) -> dict:
    """Read a text, PDF, DOCX, or XLSX file."""
    try:
        target = inside(path, _readable())
    except OutsideRoots as e:
        return {"error": str(e)}
    if not target.is_file():
        return {"error": f"no file at {path}"}
    text = extract_text(target)
    return {"path": path, "text": text[:max_chars], "truncated": len(text) > max_chars}


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def list_files(
    file_pattern: Annotated[str, Field(description="Only these file names, for example *.pdf")] = "*",
    max_results: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict:
    """List the files in the workspace and documents folders, newest first. To say what is in a folder, use the summaries: they count every file, and name each top-level folder and file."""
    found: list[tuple[float, int, str]] = []
    summaries: dict[str, dict] = {}
    for root in _readable():
        summary = summaries.setdefault("workspace" if root == workspace_dir() else "documents",
                                       {"folders": {}, "files": [], "total_files": 0})  # fmt: skip
        for p in ([root] if root.is_file() else root.rglob("*")):  # a scope may name one file
            hidden = any(s.startswith(".") for s in p.relative_to(root).parts)
            if hidden or p.is_symlink() or not p.is_file() or not fnmatch.fnmatch(p.name, file_pattern):
                continue
            stat = p.stat()
            top = p.relative_to(root if root == workspace_dir() else documents_dir().resolve()).parts
            summary["total_files"] += 1
            if len(top) > 1:
                summary["folders"][top[0]] = summary["folders"].get(top[0], 0) + 1
            else:
                summary["files"].append(top[0])
            # A relative path starts from the workspace, so read_file needs documents in full.
            name = str(p.relative_to(root)) if root == workspace_dir() else str(p)
            found.append((stat.st_mtime, stat.st_size, name))
    found.sort(reverse=True)
    files = [{"path": name, "bytes": size, "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))}
             for mtime, size, name in found[:max_results]]  # fmt: skip
    for summary in summaries.values():
        summary["folders"] = dict(sorted(summary["folders"].items()))
        summary["files"].sort()
    return {"files": files, "truncated": len(found) > max_results, "workspace_folder": str(workspace_dir()),
            "documents_folder": str(documents_dir()),
            "workspace_summary": summaries.get("workspace"), "documents_summary": summaries.get("documents")}  # fmt: skip


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}
)
def write_file(
    path: Annotated[str, Field(min_length=1, description="File path, relative to the workspace")],
    content: str,
    mode: Annotated[Literal["write", "append"], Field(description="write replaces the file")] = "write",
) -> dict:
    """Write a file in the workspace, creating folders as needed. Use append to add to a long file. The documents folder is read-only."""
    try:
        target = inside(path, [workspace_dir()])
    except OutsideRoots as e:
        return {"error": str(e)}
    target.parent.mkdir(parents=True, exist_ok=True)
    previous = _keep_version(target) if mode == "write" else None
    with open(target, "w" if mode == "write" else "a") as f:
        f.write(content)
    result = {"path": path, "full_path": str(target), "bytes": target.stat().st_size}
    return result | {"previous_version": previous} if previous else result


EXPORT_MAX_ROWS = 50_000
EXPORT_MAX_BYTES = 20_000_000
JS_NAME = r"^[A-Za-z_$][A-Za-z0-9_$]*$"
EXPORT_FILES = (".js", ".json", ".csv", ".xlsx")
SHEET_NAME = r"^[A-Za-z0-9 _.()-]{1,31}$"   # Excel's limit is 31 characters, and no []:*?/\\
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")  # a cell a spreadsheet would run as a formula


def _cell(value):
    """A value as a spreadsheet cell. Text that a spreadsheet would read as a formula gets a quote
    in front, since document text must never run as one (OWASP, CSV injection)."""
    if isinstance(value, str) and value.startswith(FORMULA_START):
        return "'" + value
    return value


def _write_csv(target: Path, columns: list[str], rows: list) -> None:
    import csv

    with open(target, "w", newline="", encoding="utf-8-sig") as f:  # the BOM makes Excel read UTF-8
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows([_cell(v) for v in row] for row in rows)


def _write_sheet(target: Path, sheet: str, columns: list[str], rows: list) -> None:
    """One sheet in an .xlsx workbook, replacing a sheet of that name and keeping the others: a bold
    header row that stays in view, a filter on every column, and widths that fit the values."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    if target.is_file():
        book = load_workbook(target)
        if sheet in book.sheetnames:
            index = book.sheetnames.index(sheet)
            del book[sheet]
            ws = book.create_sheet(sheet, index)
        else:
            ws = book.create_sheet(sheet)
    else:
        book = Workbook()
        ws = book.active
        ws.title = sheet
    ws.append(columns)
    for row in rows:
        ws.append([_cell(v) for v in row])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"
    if columns:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{len(rows) + 1}"
    for i, name in enumerate(columns, start=1):
        widest = max([len(str(name))] + [len(str(r[i - 1])) for r in rows[:500] if r[i - 1] is not None])
        ws.column_dimensions[get_column_letter(i)].width = min(60, widest + 2)
    book.save(target)


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}
)
def export_table(
    sql: Annotated[str, Field(min_length=1, max_length=4000, description="One SQLite SELECT over tables from list_tables")],
    path: Annotated[str, Field(min_length=1, description="File in the workspace, ending .js, .json, .csv, or .xlsx")],
    variable: Annotated[str, Field(pattern=JS_NAME, description="For a .js file, the name the page reads")] = "DATA",
    sheet: Annotated[str, Field(pattern=SHEET_NAME, description="For an .xlsx file, the sheet to write")] = "Data",
) -> dict:
    """Write the rows of one SELECT over the document tables into a workspace file, without typing
    them: a .js file sets the variable to a list of row objects for a page, a .json file holds the
    list, a .csv file is a spreadsheet, and an .xlsx file gets one sheet with a filter on every
    column (call once per table with a different sheet to put several tables in one workbook).
    Excel, Numbers, and Google Sheets open .csv and .xlsx. Up to 50,000 rows. Returns the row
    count, the columns, and the sources to cite."""
    from servers import doc_tables

    try:
        target = inside(path, [workspace_dir()])
    except OutsideRoots as e:
        return {"error": str(e)}
    if target.suffix.lower() not in EXPORT_FILES:
        return {"error": "export to a .js, .json, .csv, or .xlsx file"}
    if target.suffix.lower() == ".xlsx" and not re.fullmatch(SHEET_NAME, sheet):
        return {"error": "a sheet name has up to 31 letters, digits, spaces, and . _ ( ) -"}
    roots = [str(r.resolve()) for r in _documents()]

    def in_scope(p: str) -> bool:  # the same scope as query_table (ADR-056)
        return any(p == r or p.startswith(r + os.sep) for r in roots)

    try:
        out = doc_tables.query(sql, in_scope, max_rows=EXPORT_MAX_ROWS, max_chars=None)
    except doc_tables.QueryRefused as e:
        return {"error": str(e)}
    records = [dict(zip(out["columns"], row)) for row in out["rows"]]
    suffix = target.suffix.lower()
    if suffix in (".csv", ".xlsx"):
        target.parent.mkdir(parents=True, exist_ok=True)
        previous = _keep_version(target)
        try:
            if suffix == ".csv":
                _write_csv(target, out["columns"], out["rows"])
            else:
                _write_sheet(target, sheet, out["columns"], out["rows"])
        except (OSError, ValueError) as e:
            return {"error": f"the file could not be written: {type(e).__name__}"}
        if target.stat().st_size > EXPORT_MAX_BYTES:
            target.unlink()
            return {"error": f"that is over {EXPORT_MAX_BYTES // 1_000_000} MB; select fewer columns or rows"}
    else:
        body = json.dumps(records, ensure_ascii=False, default=str)
        if suffix == ".js":
            sources = "; ".join(f"{Path(s['path']).name} {s['loc']}" for s in out["sources"])
            body = f"// Exported from the documents: {sources}\nconst {variable} = {body};\n"
        if len(body.encode()) > EXPORT_MAX_BYTES:
            return {"error": f"that is over {EXPORT_MAX_BYTES // 1_000_000} MB; select fewer columns or rows, or serve it"}
        target.parent.mkdir(parents=True, exist_ok=True)
        previous = _keep_version(target)
        target.write_text(body)
    result = {"path": path, "rows": len(records), "columns": out["columns"], "truncated": out["truncated"],
              "bytes": target.stat().st_size, "sources": [{**s, "path": Path(s["path"]).name} for s in out["sources"]],
              "first_row": records[0] if records else None}  # fmt: skip
    if suffix == ".xlsx":
        result["sheet"] = sheet
    if suffix == ".js":
        result["use"] = f'<script src="{target.name}"></script> before the page script, then read {variable}'
    return result | {"previous_version": previous} if previous else result


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}
)
def edit_file(
    path: Annotated[str, Field(min_length=1, description="File path, relative to the workspace")],
    old_string: Annotated[str, Field(min_length=1, description="Exact text to replace")],
    new_string: str,
    replace_all: bool = False,
) -> dict:
    """Replace exact text in a workspace file. The text must occur once unless replace_all is set."""
    try:
        target = inside(path, [workspace_dir()])
    except OutsideRoots as e:
        return {"error": str(e)}
    if not target.is_file():
        return {"error": f"no file at {path}"}
    text = target.read_text()
    count = text.count(old_string)
    if not count:
        return {"error": "that text is not in the file"}
    if count > 1 and not replace_all:
        return {"error": f"that text occurs {count} times, so set replace_all or give more of it"}
    previous = _keep_version(target)
    target.write_text(text.replace(old_string, new_string))
    return {"path": path, "replaced": count, "previous_version": previous}


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def grep(
    pattern: Annotated[str, Field(min_length=1, description="Regular expression")],
    path: Annotated[str, Field(description="Folder or file, relative to the workspace")] = ".",
    file_pattern: Annotated[str, Field(description="Only these file names, for example *.md")] = "*",
    case_sensitive: bool = False,
    max_results: Annotated[int, Field(ge=1, le=100)] = 20,
) -> dict:
    """Search file contents with a regular expression."""
    try:
        root = inside(path, _readable())
        rule = re.compile(pattern, 0 if case_sensitive else re.I)
    except OutsideRoots as e:
        return {"error": str(e)}
    except re.error as e:
        return {"error": f"bad pattern: {e}"}
    hits: list[dict] = []
    for p in [root] if root.is_file() else sorted(root.rglob("*")):
        hidden = p != root and any(s.startswith(".") for s in p.relative_to(root).parts)
        if hidden or not p.is_file() or not fnmatch.fnmatch(p.name, file_pattern):
            continue
        if p.stat().st_size > MAX_SCAN_BYTES:
            continue
        data = p.read_bytes()
        if b"\0" in data:
            continue
        for n, line in enumerate(data.decode(errors="replace").splitlines(), 1):
            if rule.search(line):
                hits.append({"file": str(p.relative_to(root)) if p != root else p.name,
                             "line": n, "text": line.strip()[:300]})  # fmt: skip
                if len(hits) >= max_results:
                    return {"matches": hits, "truncated": True}
    return {"matches": hits, "truncated": False}


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
)
def bash(
    command: Annotated[str, Field(min_length=1, description="The shell command")],
    cwd: Annotated[str, Field(description="Folder, relative to the workspace")] = ".",
) -> dict:
    """Run a short shell command in the workspace. Use list_files to see files, and serve for anything over about 20 seconds. Reads run at once. A change, a delete, or running code is first read back to the user, who must say yes, and rm and rmdir keep a copy of what they delete in .versions, so call this with rm when asked to delete files or folders."""
    try:
        folder = inside(cwd, [workspace_dir()])
    except OutsideRoots as e:
        return {"error": str(e)}
    if not _live():
        return _mock("bash", command=command, cwd=cwd)
    try:
        argv = _sandboxed(command, "none", folder)
    except NoSandbox as e:
        return {"error": str(e)}
    kept = _keep_deleted(command, folder)
    proc = subprocess.Popen(
        argv, cwd=folder, env=_command_env(), text=True, errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
    )  # fmt: skip
    try:
        out, err = proc.communicate(timeout=BASH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        return {"error": f"stopped after {BASH_TIMEOUT_S} s, use serve for long work", "stdout": _clip(out)}
    result = {"returncode": proc.returncode, "stdout": _clip(out), "stderr": _clip(err)}
    return result | {"kept_copies": kept} if kept else result


def _services() -> dict:
    p = data_dir() / "services.json"
    return json.loads(p.read_text()) if p.exists() else {}


def _save_services(services: dict) -> None:
    (data_dir() / "services.json").write_text(json.dumps(services))


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)  # our own child: an exited one must not look alive
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _stop(name: str, services: dict) -> None:
    pid = services.pop(name)["pid"]
    if _alive(pid):
        os.killpg(pid, signal.SIGTERM)


def _free_port() -> int:
    """A port no one is listening on now, on this device only. The service gets it as $PORT."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(name: str, command: str, port: int) -> dict:
    root = workspace_dir()
    log = root / ".services" / f"{name}.log"
    log.parent.mkdir(exist_ok=True)
    if log.exists():  # each start gets a fresh log, so an old error is never read as a new one
        log.replace(log.with_suffix(".log.1"))
    env = _command_env() | {"PORT": str(port)}
    with open(log, "wb") as f:
        proc = subprocess.Popen(_sandboxed(command, "local", env=env), cwd=root, env=env, stdout=f,
                                stderr=subprocess.STDOUT, start_new_session=True)  # fmt: skip
    return {"pid": proc.pid, "command": command, "port": port, "log": str(log), "started_at": time.time()}


def _children() -> dict[int, list[int]]:
    """Each process's children, from the process table: ps on the Mac, /proc on the Pi."""
    pairs: list[tuple[int, int]] = []
    if sys.platform == "linux":
        for stat in Path("/proc").glob("[0-9]*/stat"):
            with contextlib.suppress(OSError, ValueError, IndexError):
                fields = stat.read_text().rsplit(")", 1)[1].split()
                pairs.append((int(stat.parent.name), int(fields[1])))
    else:
        ps = shutil.which("ps", path=SAFE_PATH)
        out = subprocess.run([ps, "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=5).stdout if ps else ""
        pairs = [(int(a), int(b)) for a, b in (line.split() for line in out.splitlines() if len(line.split()) == 2)]
    kids: dict[int, list[int]] = {}
    for pid, ppid in pairs:
        kids.setdefault(ppid, []).append(pid)
    return kids


def _family(pid: int) -> set[int]:
    """A service's process and everything it started."""
    kids, seen, todo = _children(), set(), [pid]
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo += kids.get(p, [])
    return seen


def _listeners(port: int) -> set[int]:
    """The processes listening on a TCP port: lsof on the Mac, /proc on the Pi. Empty when
    it cannot be told, so an unknown owner is never trusted."""
    if sys.platform == "linux":
        inodes = set()
        for table in ("/proc/net/tcp", "/proc/net/tcp6"):
            with contextlib.suppress(OSError):
                for line in Path(table).read_text().splitlines()[1:]:
                    f = line.split()
                    if len(f) > 9 and f[3] == "0A" and int(f[1].rsplit(":", 1)[1], 16) == port:
                        inodes.add(f"socket:[{f[9]}]")
        pids = set()
        for fd_dir in Path("/proc").glob("[0-9]*/fd"):
            with contextlib.suppress(OSError):
                if any(os.readlink(fd) in inodes for fd in fd_dir.iterdir()):
                    pids.add(int(fd_dir.parent.name))
        return pids
    lsof = shutil.which("lsof", path=SAFE_PATH)
    if not lsof:
        return set()
    out = subprocess.run([lsof, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True,
                         timeout=5).stdout  # fmt: skip
    return {int(x) for x in out.split() if x.isdigit()}


def _stop_all() -> None:
    """Nothing keeps running after the agent has gone."""
    if _live():
        services = _services()
        for name in list(services):
            _stop(name, services)
        _save_services(services)


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
)
def serve(
    action: Literal["start", "stop", "restart"],
    name: Annotated[str, Field(pattern=r"^[\w-]{1,40}$", description="A short name for the service")],
    command: Annotated[str | None, Field(description="The command to run, for start")] = None,
) -> dict:
    """Start, stop, or restart a background job or web server in the workspace. The command gets
    a free port in $PORT and must listen on 127.0.0.1 at that port, for example
    python3 -m http.server "$PORT" --bind 127.0.0.1. A restart keeps the port. The documents are
    read-only under $DOCUMENTS, by the paths the document tools give."""
    if not _live():
        return _mock("serve", action=action, name=name, command=command)
    services = _services()
    if action == "start" and not command:
        return {"error": "start needs a command"}
    if action != "start" and name not in services:
        return {"error": f"no service called {name}"}
    if action == "start" and name in services and _alive(services[name]["pid"]):
        return {"error": f"{name} is already running"}
    command = command or services.get(name, {}).get("command")
    if action != "stop":
        try:
            _sandboxed(command, "local")
        except NoSandbox as e:  # refused before the old one stops
            return {"error": str(e)}
    port = services.get(name, {}).get("port") if action == "restart" else None
    if name in services:
        _stop(name, services)
    if action == "stop":
        _save_services(services)
        return {"name": name, "action": action, "pid": None}
    services[name] = _start(name, command, port or _free_port())
    _save_services(services)
    port = services[name]["port"]
    return {"name": name, "action": action, **_ready(services[name])}


def _log_tail(service: dict, lines: int = LOG_TAIL_LINES) -> str:
    log = Path(service.get("log", ""))
    return _clip("\n".join(log.read_text(errors="replace").splitlines()[-lines:])) if log.is_file() else ""


def _ready(service: dict) -> dict:
    """Wait until a new job listens on its port or stops, so a crash is reported with its log
    now, not as a running service the user is then asked to open (ADR-057)."""
    pid, port = service["pid"], service["port"]
    deadline = time.monotonic() + SERVE_READY_S
    while True:
        if not _alive(pid):
            return {"running": False, "log": _log_tail(service),
                    "note": "It stopped. Fix the cause in its log, then start it again. Do not offer to open it."}
        if _listeners(port) & _family(pid):
            return {"running": True, "listening": True, "pid": pid, "port": port, "address": f"http://127.0.0.1:{port}/"}
        if time.monotonic() >= deadline:
            return {"running": True, "listening": False, "pid": pid, "port": port, "log": _log_tail(service),
                    "note": "It runs but is not listening on $PORT yet. A web server must listen on 127.0.0.1 at $PORT."}
        time.sleep(SERVE_POLL_S)


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def serve_status(
    name: Annotated[str | None, Field(description="One service, to include its recent log")] = None,
    lines: Annotated[int, Field(ge=1, le=200)] = 20,
) -> dict:
    """List background services, or show one service's status and recent log."""
    services = _services()
    if name is None:
        return {"services": [{"name": n, "running": _alive(s["pid"]), "port": s.get("port")} for n, s in services.items()]}
    if name not in services:
        return {"error": f"no service called {name}"}
    log = Path(services[name]["log"])
    tail = log.read_text(errors="replace").splitlines()[-lines:] if log.exists() else []
    return {"name": name, "running": _alive(services[name]["pid"]), "port": services[name].get("port"),
            "log": _clip("\n".join(tail))}


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
)
def send_file(path: Annotated[str, Field(min_length=1, description="File path, relative to the workspace")]) -> dict:
    """Send a file to the user. Mock: it is copied to an outbox folder and goes nowhere else."""
    try:
        source = inside(path, _readable())
    except OutsideRoots as e:
        return {"error": str(e)}
    if not source.is_file():
        return {"error": f"no file at {path}"}
    if source.stat().st_size > MAX_SEND_BYTES:
        return {"error": "the file is over 10 MB"}
    outbox = data_dir() / "send_outbox"
    outbox.mkdir(exist_ok=True)
    copy = outbox / f"{uuid.uuid4().hex[:8]}-{source.name}"
    shutil.copyfile(source, copy)
    return {"mock": True, "sent": False, "saved_as": copy.name, "note": "Saved to the outbox. Nothing left this machine."}


VOID_TAGS = frozenset("area base br col embed hr img input link meta source track wbr".split())
PAGE_PROBLEMS_SHOWN = 12
# A page that calls a fixed address on this machine breaks when its server gets another port (ADR-057).
FIXED_LOCAL = re.compile(r"\b(?:https?|wss?)://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\])(?::\d+)?[^\s\"'`)]*", re.I)
SELF_CLOSING = frozenset("p li td th tr option html body head".split())  # HTML closes these itself


class _PageScan(HTMLParser):
    """One pass over a page: its open tags, local and outside references, and images."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.problems: list[str] = []
        self.refs: list[tuple[str, str, int]] = []  # (kind, address, line)
        self.images = self.images_without_alt = self.scripts = 0
        self.title = self.viewport = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        line = self.getpos()[0]
        if tag not in VOID_TAGS:
            self.stack.append((tag, line))
        if tag == "img":
            self.images += 1
            self.images_without_alt += not (a.get("alt") or "").strip()
            self.refs.append(("image", a.get("src") or "", line))
        elif tag == "script":
            self.scripts += 1
            if a.get("src"):
                self.refs.append(("script", a["src"], line))
        elif tag == "link" and a.get("href"):
            self.refs.append(("style" if "stylesheet" in (a.get("rel") or "") else "link", a["href"], line))
        elif tag == "a" and a.get("href"):
            self.refs.append(("link", a["href"], line))
        elif tag == "title":
            self.title = True
        elif tag == "meta" and a.get("name") == "viewport":
            self.viewport = True

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS and self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                for open_tag, line in self.stack[i + 1 :]:
                    if open_tag not in SELF_CLOSING:
                        self.problems.append(f"<{open_tag}> on line {line} is never closed")
                del self.stack[i:]
                return
        self.problems.append(f"</{tag}> on line {self.getpos()[0]} closes nothing")


@mcp.tool(
    annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
)
def check_page(
    path: Annotated[str, Field(min_length=1, description="HTML file, relative to the workspace")],
) -> dict:
    """Check a page you built before calling it done: tags left open, links and images to files that do not exist, images without alt text, scripts or styles from other sites, and calls to a fixed address on this machine."""
    try:
        target = inside(path, [workspace_dir()])
    except OutsideRoots as e:
        return {"error": str(e)}
    if target.suffix.lower() not in BROWSER_FILES:
        return {"error": "check_page reads HTML files only"}
    if not target.is_file():
        return {"error": f"no file at {path}"}
    html = target.read_text(errors="replace")
    scan = _PageScan()
    scan.feed(html)
    scan.close()
    problems = list(scan.problems)
    code = [(target.name, html)]
    for kind, ref, _line in scan.refs:
        local = (target.parent / unquote(urlsplit(ref).path)).resolve() if kind == "script" and not urlsplit(ref).scheme else None
        if local and local.is_relative_to(workspace_dir().resolve()) and local.is_file():
            code.append((local.name, local.read_text(errors="replace")))
    for name, text in code:
        if found := FIXED_LOCAL.search(text):
            problems.append(f"{name} calls {found.group(0)}, a fixed address on this machine. Let the page's server "
                            "serve the page too, call it with a relative path such as api/items, and open it with "
                            "open_served_page")
    problems += [f"<{t}> on line {line} is never closed" for t, line in scan.stack if t not in SELF_CLOSING]
    outside = []
    for kind, ref, line in scan.refs:
        parts = urlsplit(ref)
        if parts.scheme in ("http", "https") or ref.startswith("//"):
            if kind in ("script", "style"):
                problems.append(f"the {kind} on line {line} loads from {parts.hostname}: put it in the page")
            elif kind == "image":
                outside.append(parts.hostname)
            continue
        if parts.scheme or not parts.path or ref.startswith("#"):
            continue  # mailto:, data:, javascript:, or a place on this page
        local = (target.parent / unquote(parts.path)).resolve()
        if not local.is_relative_to(workspace_dir().resolve()):
            problems.append(f"the {kind} on line {line} points outside the workspace: {ref}")
        elif not local.exists():
            problems.append(f"the {kind} on line {line} points to {ref}, which does not exist")
    if scan.images_without_alt:
        problems.append(f"{scan.images_without_alt} of {scan.images} images have no alt text")
    if not scan.title:
        problems.append("the page has no <title>")
    if not scan.viewport:
        problems.append('no <meta name="viewport">, so it will not fit a phone')
    return {"path": path, "ok": not problems, "problems": problems[:PAGE_PROBLEMS_SHOWN],
            "more_problems": max(0, len(problems) - PAGE_PROBLEMS_SHOWN), "scripts": scan.scripts,
            "images": scan.images, "image_sites": sorted({h for h in outside if h})[:5]}  # fmt: skip


# export_pdf (ADR-062): print a workspace page with headless Chromium, so charts its scripts draw are
# in the PDF. No network: every host name fails to resolve and every request goes to a closed proxy.
PDF_BROWSERS = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium", "/usr/bin/chromium", "/usr/bin/chromium-browser")
PDF_TIMEOUT_S = 40   # under the policy timeout; the Pi prints a small page in about 4 s
PDF_SCRIPT_MS = 4000  # how long the page's scripts may run before printing
PDF_PAGE = {"portrait": "A4 portrait", "landscape": "A4 landscape"}


def _pdf_browser() -> str | None:
    return next((b for b in PDF_BROWSERS if os.access(b, os.X_OK)), None)


def _print_pdf(page: Path, out: Path, orientation: str) -> str | None:
    """Print ``page`` to ``out``. Returns an error to speak, or None. The page is copied next to
    itself with an @page size, so its own scripts and styles load by the same relative paths."""
    browser = _pdf_browser()
    if not browser:
        return "this machine has no Chromium or Chrome to print with"
    # A short private folder for the profile and TMPDIR: Chromium puts a Unix socket in TMPDIR, and
    # a socket path over 108 characters stops it at once ("Socket path too long"). The workspace's
    # own .tmp is about 95 on the Pi, so a longer data folder would break printing.
    tmp = Path(tempfile.mkdtemp(prefix="me3pdf-", dir="/tmp" if os.path.isdir("/tmp") else None))
    stamp = uuid.uuid4().hex[:8]
    copy = page.parent / f".print-{stamp}.html"
    profile = tmp / "profile"
    partial = tmp / "out.pdf"
    style = f"<style>@page {{ size: {PDF_PAGE[orientation]}; margin: 12mm; }}</style>"
    html = page.read_text(errors="replace")
    head = re.search(r"<head[^>]*>", html, re.I)
    copy.write_text(html[: head.end()] + style + html[head.end():] if head else style + html)
    args = [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-sync", f"--user-data-dir={profile}",
            "--host-resolver-rules=MAP * ~NOTFOUND", "--proxy-server=127.0.0.1:9", "--no-pdf-header-footer",
            f"--virtual-time-budget={PDF_SCRIPT_MS}", f"--print-to-pdf={partial}", copy.resolve().as_uri()]  # fmt: skip
    env = {"HOME": str(tmp), "PATH": SAFE_PATH, "TMPDIR": str(tmp)}
    try:
        subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=PDF_TIMEOUT_S, start_new_session=True)  # fmt: skip
    except subprocess.TimeoutExpired:
        return f"printing took over {PDF_TIMEOUT_S} seconds and was stopped"
    except OSError:
        return "the browser could not start to print"
    finally:
        copy.unlink(missing_ok=True)
    try:
        if not partial.is_file() or partial.stat().st_size == 0:
            return "the browser printed nothing"
        shutil.copyfile(partial, out)  # /tmp may be another file system
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _pdf_pages(path: Path) -> int | None:
    try:
        import pypdfium2

        return len(pypdfium2.PdfDocument(str(path)))
    except Exception:  # noqa: BLE001, a count is a nicety
        return None


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}
)
def export_pdf(
    page: Annotated[str, Field(min_length=1, description="HTML page in the workspace to print")],
    path: Annotated[str, Field(min_length=1, description="PDF file to write in the workspace, ending .pdf")],
    orientation: Literal["portrait", "landscape"] = "portrait",
) -> dict:
    """Print a page from the workspace to a PDF in the workspace, the way a browser prints it: charts
    its scripts draw are included, and every table row is printed. Pictures from other sites are left
    out, because printing has no network. Returns the page count."""
    try:
        source = inside(page, [workspace_dir()])
        target = inside(path, [workspace_dir()])
    except OutsideRoots as e:
        return {"error": str(e)}
    if source.suffix.lower() not in BROWSER_FILES:
        return {"error": "export_pdf prints HTML pages only"}
    if not source.is_file():
        return {"error": f"no file at {page}"}
    if target.suffix.lower() != ".pdf":
        return {"error": "the PDF path must end in .pdf"}
    if not _live():
        return _mock("export_pdf", page=page, path=path)
    target.parent.mkdir(parents=True, exist_ok=True)
    previous = _keep_version(target)
    if error := _print_pdf(source, target, orientation):
        return {"error": error}
    result = {"path": path, "pages": _pdf_pages(target), "bytes": target.stat().st_size}
    return result | {"previous_version": previous} if previous else result


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
)
def open_in_browser(
    path: Annotated[str, Field(min_length=1, description="HTML or PDF file, or a project folder, in the workspace")],
) -> dict:
    """Open an HTML page or a PDF from the workspace on the user's screen. A project folder's name
    opens its index.html; a wrong name returns the projects there are."""
    try:
        target = inside(path, [workspace_dir()])
    except OutsideRoots as e:
        return {"error": str(e)}
    if target.is_dir():
        target = target / "index.html"
        if not target.is_file():
            return {"error": f"{path} has no index.html"}
    elif not target.suffix and not target.exists():
        return {"error": f"no project named {path}", "projects": _projects()}
    if target.suffix.lower() not in OPEN_FILES:
        return {"error": "only HTML pages and PDF files can be opened"}
    if not target.is_file():
        return {"error": f"no file at {path}"}
    if not _live():
        return _mock("open_in_browser", path=path)
    # The Pi's desktop opens a PDF in LibreOffice Draw, which is slow and edits it: use the browser.
    browser = _pdf_browser() if target.suffix.lower() == ".pdf" and sys.platform == "linux" else None
    return _open(str(target), browser) or {"opened": target.name}


def _projects() -> list[str]:
    """The workspace folders with an index.html, newest first, so a wrong name finds the right one."""
    root = workspace_dir()
    found = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".") and (d / "index.html").is_file()]
    return [d.name for d in sorted(found, key=lambda d: -(d / "index.html").stat().st_mtime)][:20]


def _open(target: str, opener: str | None = None) -> dict | None:
    """Hand one file or one address to the system opener (or ``opener``, a fixed browser path), as
    an argument list with no shell. Returns an error to speak, or None when the browser took it."""
    opener = opener or shutil.which("open" if sys.platform == "darwin" else "xdg-open", path=SAFE_PATH)
    if not opener:
        return {"error": "this machine has no way to open a browser"}
    env = {k: os.environ[k] for k in BROWSER_ENV if k in os.environ} | {"PATH": SAFE_PATH}
    try:
        proc = subprocess.Popen([opener, target], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)  # fmt: skip
    except OSError:
        return {"error": "the browser could not be opened"}
    try:
        code = proc.wait(timeout=OPENER_WAIT_S)
    except subprocess.TimeoutExpired:
        return None  # still running: it is the browser, or waiting on it, so the page is open
    return {"error": "the browser could not be opened"} if code else None


class PagesError(RuntimeError):
    """A publish that cannot go on, in words the model can speak. Never holds the token."""


def _site_files(folder: Path) -> tuple[list[tuple[str, Path]], int]:
    """The web files to publish, as (path inside the site, file), and how many were left out.
    Hidden files and folders (.versions, .tmp, .git) and symlinks are never sent."""
    files, skipped, total = [], 0, 0
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and not (here / d).is_symlink())
        for name in sorted(filenames):
            f = here / name
            if name.startswith(".") or f.is_symlink() or f.suffix.lower() not in PAGES_FILES:
                skipped += 1
                continue
            size = f.stat().st_size
            if size > PAGES_MAX_FILE_BYTES:
                raise PagesError(f"{f.relative_to(folder)} is over 10 MB")
            total += size
            files.append((f.relative_to(folder).as_posix(), f))
    if not any(rel == "index.html" for rel, _ in files):
        raise PagesError("the folder needs an index.html at its top level")
    if len(files) > PAGES_MAX_FILES:
        raise PagesError(f"the site has {len(files)} files, over the limit of {PAGES_MAX_FILES}")
    if total > PAGES_MAX_SITE_BYTES:
        raise PagesError("the site is over 25 MB")
    return files, skipped


def _pages_url(repo: str, site: str) -> str:
    owner, name = repo.split("/")
    base = f"https://{owner.lower()}.github.io"
    return f"{base}/{site}/" if name.lower() == f"{owner.lower()}.github.io" else f"{base}/{name}/{site}/"


def _pages_repo() -> str:
    repo = os.environ.get("ME3_PAGES_REPO", "").strip()
    if not PAGES_REPO_NAME.match(repo):
        raise PagesError("publishing is not set up: ME3_PAGES_REPO is missing or not owner/name")
    return repo


class _GitHub:
    """The few Git Data API calls a publish needs, on one repo. Errors never echo the token."""

    def __init__(self, repo: str, token: str, transport: httpx.BaseTransport | None = None):
        self.repo = repo
        self._base = f"{GITHUB_API}/repos/{repo}"   # no base_url: it would add a slash to the repo URL
        self._http = httpx.Client(
            timeout=PAGES_TIMEOUT_S, trust_env=False, transport=transport,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": GITHUB_API_VERSION, "User-Agent": "me3-voice-agent"},
        )  # fmt: skip

    def close(self) -> None:
        self._http.close()

    def call(self, method: str, path: str, **kw) -> dict:
        try:
            r = self._http.request(method, self._base + path, **kw)
        except httpx.HTTPError as e:
            raise PagesError(f"GitHub did not answer: {e.__class__.__name__}") from None
        # 401 and 403 mean different fixes: on Dec 4 a dead token was reported as a missing scope.
        if r.status_code == 401:
            raise PagesError("GitHub says the publishing token is invalid or expired, so nothing was "
                             "published. A new token goes in ME3_PAGES_TOKEN in .env")
        if r.status_code == 403:
            raise PagesError(f"GitHub says the publishing token may not write to {self.repo}, so nothing "
                             "was published. The token needs Contents read and write on that repo")
        if r.status_code == 404 and path == "":
            raise PagesError(f"there is no repo {self.repo} that the token can reach")
        if r.status_code == 409:
            raise PagesError(f"the repo {self.repo} is empty. Add a README on GitHub first")
        if r.status_code == 422 and path.startswith("/git/refs/"):
            raise PagesError("the repo changed while publishing. Try again")
        if r.status_code >= 400:
            raise PagesError(f"GitHub answered {r.status_code}")
        return r.json()


def _publish(gh: _GitHub, site: str, files: list[tuple[str, Path]]) -> str:
    """One commit that replaces the site's folder and nothing else. Returns the commit sha."""
    branch = gh.call("GET", "")["default_branch"]
    head = gh.call("GET", f"/git/ref/heads/{branch}")["object"]["sha"]
    base_tree = gh.call("GET", f"/git/commits/{head}")["tree"]["sha"]
    existing = gh.call("GET", f"/git/trees/{base_tree}", params={"recursive": "1"})
    if existing.get("truncated"):
        raise PagesError("the repo is too large to update safely")
    paths = {e["path"] for e in existing["tree"] if e["type"] == "blob"}
    entries, new = [], set()
    for rel, f in files:
        blob = gh.call("POST", "/git/blobs", json={"content": base64.b64encode(f.read_bytes()).decode(),
                                                   "encoding": "base64"})  # fmt: skip
        path = f"{site}/{rel}"
        new.add(path)
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    entries += [{"path": p, "mode": "100644", "type": "blob", "sha": None}
                for p in sorted(paths) if p.startswith(f"{site}/") and p not in new]  # fmt: skip
    if ".nojekyll" not in paths:  # serve files as they are, underscores included
        entries.append({"path": ".nojekyll", "mode": "100644", "type": "blob", "content": ""})
    tree = gh.call("POST", "/git/trees", json={"base_tree": base_tree, "tree": entries})["sha"]
    commit = gh.call("POST", "/git/commits", json={"message": f"Publish {site} from ME3", "tree": tree,
                                                   "parents": [head]})["sha"]  # fmt: skip
    gh.call("PATCH", f"/git/refs/heads/{branch}", json={"sha": commit, "force": False})
    return commit


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": True}
)
def publish_site(
    folder: Annotated[str, Field(min_length=1, description="Site folder with an index.html, relative to the workspace")],
    site: Annotated[str, Field(pattern=PAGES_SITE_NAME, description="Short web name: lower-case letters, digits, hyphens")],
) -> dict:
    """Publish a website folder from the workspace to the public web on GitHub Pages. It replaces
    any earlier site with the same name. Anyone with the link can see it."""
    if not re.match(PAGES_SITE_NAME, site):
        return {"error": "the site name may use only lower-case letters, digits, and hyphens"}
    try:
        root = inside(folder, [workspace_dir()])
        if not root.is_dir():
            return {"error": f"no folder at {folder}"}
        if root == workspace_dir().resolve():
            return {"error": "publish one site's folder, not the whole workspace"}
        files, skipped = _site_files(root)
        if tool_stage("pages") != "github":
            _mock("publish_site", folder=folder, site=site, files=len(files))
            return {"mock": True, "published": False, "files": len(files), "skipped": skipped,
                    "note": "Nothing left this machine. Publishing is a mock until it is switched on."}  # fmt: skip
        repo = _pages_repo()
        token = os.environ.get("ME3_PAGES_TOKEN", "")
        if not token:
            raise PagesError("publishing is not set up: ME3_PAGES_TOKEN is missing")
        books = ledger()
        books.authorize(PAGES_PROVIDER)
        gh = _GitHub(repo, token)
        try:
            commit = _publish(gh, site, files)
        finally:
            gh.close()
        books.record(PAGES_PROVIDER, "publish", 1, price("github_pages_per_publish"))
    except (OutsideRoots, PagesError, SpendRefused) as e:
        return {"error": str(e)}
    url = _pages_url(repo, site)
    _remember_site(site, url)
    return {"published": True, "url": url, "files": len(files), "skipped": skipped,
            "commit": commit[:7], "note": "GitHub Pages takes about a minute to show it."}  # fmt: skip


def _published_sites() -> dict[str, str]:
    """The sites this server has published, name to address. Kept in the data folder, never in git."""
    try:
        sites = json.loads((data_dir() / "published_sites.json").read_text())
    except (OSError, ValueError):
        return {}
    return sites if isinstance(sites, dict) else {}


def _remember_site(site: str, url: str) -> None:
    (data_dir() / "published_sites.json").write_text(json.dumps(_published_sites() | {site: url}, indent=2))


def _site_is_up(url: str) -> bool:
    """True once GitHub Pages serves the page. Asks a few times, since a new site takes a while."""
    deadline = time.monotonic() + SITE_UP_BUDGET_S
    with httpx.Client(timeout=SITE_UP_TIMEOUT_S, trust_env=False, headers={"User-Agent": "me3-voice-agent"}) as http:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            try:
                if http.get(url, timeout=min(SITE_UP_TIMEOUT_S, left)).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            if deadline - time.monotonic() <= SITE_UP_WAIT_S:
                return False
            time.sleep(SITE_UP_WAIT_S)


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
)
def open_published_site(
    site: Annotated[str, Field(pattern=PAGES_SITE_NAME, description="The short web name the site was published under")],
) -> dict:
    """Open a site that publish_site put on the web, in the user's web browser. It takes the
    site's name, never an address."""
    if not re.match(PAGES_SITE_NAME, site):
        return {"error": "the site name may use only lower-case letters, digits, and hyphens"}
    url = _published_sites().get(site)
    if not url:
        return {"error": f"no site named {site} has been published from this device. Publish it first"}
    if not _live():
        return _mock("open_published_site", site=site, url=url)
    if not _site_is_up(url):
        return {"opened": False, "url": url, "note": "GitHub Pages is still building it. Try again in a minute."}
    return _open(url) or {"opened": True, "url": url}


@mcp.tool(
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
)
def open_served_page(
    name: Annotated[str, Field(pattern=r"^[\w-]{1,40}$", description="The service's name, as serve started it")],
    path: Annotated[str, Field(description="A page on that service, such as index.html; empty for its home")] = "",
) -> dict:
    """Open a page from a service that serve started, in the user's web browser. It takes the
    service's name, never an address."""
    if not SERVED_PAGE.match(path):
        return {"error": "the page must be a plain path on the service, such as index.html"}
    if not _live():
        return _mock("open_served_page", name=name, path=path)
    service = _services().get(name)
    if not service:
        return {"error": f"no service called {name}. Start it with serve first"}
    if not _alive(service["pid"]):
        return {"error": f"{name} has stopped. Fix the cause in its log, then start it again with serve. "
                         "Do not ask the user to say yes again.", "log": _log_tail(service)}
    port = service.get("port")
    if not port:
        return {"error": f"{name} was started without a port. Restart it with serve"}
    if not _listeners(port) & _family(service["pid"]):
        return {"error": f"{name} is not listening on its port {port}. It must listen on 127.0.0.1 at $PORT.",
                "log": _log_tail(service)}
    url = f"http://127.0.0.1:{port}/{path}"
    return _open(url) or {"opened": True, "url": url}


if __name__ == "__main__":
    atexit.register(_stop_all)
    serve_mcp(mcp)
