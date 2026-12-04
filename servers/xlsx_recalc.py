"""Recalculate a workbook whose formulas have no saved values (ADR-058).

A workbook written by a script, never opened in Excel, keeps its formulas but no results, so
openpyxl reads every computed cell as empty: totals, margins, dashboards, reorder lists. LibreOffice
headless recalculates it. The original file is never changed: the result goes to a cache under
$ME3_DATA_DIR/xlsx_recalc, keyed by the file's content and the day, because formulas such as
TODAY() change with the date, as they would in Excel.

With no LibreOffice the original is read as it is, and the gap is logged.

A command in the sandbox reads the computed copy too: on the Pi, ``computed_copies`` gives each
workbook that has one, and the sandbox mounts the copy read-only over the original's path, so a
server that opens $DOCUMENTS/.../file.xlsx sees the values (ADR-058). sandbox-exec on the Mac
cannot remap a path, so there a command reads the original.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from loguru import logger

MAC_APP = "/Applications/LibreOffice.app/Contents/MacOS/soffice"
TIMEOUT_S = 240
# A formula cell with no value after it: <f>..</f></c>, a shared <f .../></c>, or an empty <v/>.
_NO_VALUE = re.compile(rb"<f(?:\s[^>]*)?(?:/>|>[^<]*</f>)\s*(?:<v\s*/>|<v></v>)?\s*</c>")


def needs_recalc(path: Path) -> bool:
    """True when any sheet has a formula cell without a saved result."""
    try:
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if name.startswith("xl/worksheets/") and name.endswith(".xml") and _NO_VALUE.search(z.read(name)):
                    return True
    except (zipfile.BadZipFile, OSError):
        return False
    return False


def soffice() -> str | None:
    """LibreOffice's command line, from $ME3_SOFFICE, the PATH, or the Mac app."""
    for candidate in (os.environ.get("ME3_SOFFICE"), shutil.which("soffice"), shutil.which("libreoffice"), MAC_APP):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def cache_dir() -> Path:
    from servers.common import data_dir

    return data_dir() / "xlsx_recalc"


_digests: dict[tuple[str, int, int], str] = {}


def _digest(path: Path) -> str:
    """The content hash that names a cached copy, remembered while the file is unchanged."""
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in _digests:
        _digests[key] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return _digests[key]


def _note_source(digest: str, path: Path) -> None:
    """The original's size beside its copy, so computed_copies hashes only likely matches."""
    try:
        (cache_dir() / f"{digest}.json").write_text(json.dumps({"size": path.stat().st_size}))
    except OSError:
        pass


def recalculated(path: Path, today: dt.date | None = None) -> tuple[Path, str | None]:
    """The file to read, and the day its values were computed for (None: read as saved)."""
    if not needs_recalc(path):
        return path, None
    day = (today or dt.date.today()).isoformat()
    digest = _digest(path)
    cached = cache_dir() / f"{digest}-{day}.xlsx"
    if cached.exists():
        _note_source(digest, path)
        return cached, day
    command = soffice()
    if command is None:
        logger.warning(f"{path.name}: formulas have no saved values and LibreOffice is not installed; "
                       "computed cells read as empty (ADR-058)")  # fmt: skip
        return path, None
    cached.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="me3_recalc_") as tmp:
        tmp_path = Path(tmp)
        source = tmp_path / "in" / f"{digest}.xlsx"
        source.parent.mkdir()
        shutil.copyfile(path, source)
        # A profile of its own, so a parallel parse or an open LibreOffice window cannot lock it.
        profile = f"-env:UserInstallation={(tmp_path / 'profile').as_uri()}"
        try:
            subprocess.run([command, profile, "--headless", "--calc", "--convert-to", "xlsx",
                            "--outdir", str(tmp_path / "out"), str(source)],
                           capture_output=True, timeout=TIMEOUT_S, check=True)  # fmt: skip
        except (subprocess.SubprocessError, OSError) as e:
            logger.warning(f"{path.name}: LibreOffice could not recalculate it ({type(e).__name__}); read as saved")
            return path, None
        out = tmp_path / "out" / source.name
        if not out.exists():
            logger.warning(f"{path.name}: LibreOffice wrote nothing; read as saved")
            return path, None
        shutil.move(str(out), cached)
    _note_source(digest, path)
    for old in cache_dir().glob(f"{digest}-*.xlsx"):
        if old != cached:
            old.unlink(missing_ok=True)
    logger.info(f"{path.name}: recalculated with LibreOffice for {day}")
    return cached, day


def computed_copies(roots: list[Path]) -> list[tuple[Path, Path]]:
    """(original, computed copy) for each workbook under ``roots`` that has a copy, newest day first
    found. Only cached copies count: this never starts LibreOffice, so a command never waits for it."""
    folder = cache_dir()
    if not folder.is_dir():
        return []
    by_size: dict[int, set[str]] = {}
    for note in folder.glob("*.json"):
        try:
            by_size.setdefault(int(json.loads(note.read_text())["size"]), set()).add(note.stem)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    pairs: list[tuple[Path, Path]] = []
    for root in roots:
        for original in sorted(root.rglob("*.xlsx")) if root.is_dir() else []:
            try:
                if original.stat().st_size not in by_size or _digest(original) not in by_size[original.stat().st_size]:
                    continue
            except OSError:
                continue
            copies = sorted(folder.glob(f"{_digest(original)}-*.xlsx"))  # ISO days sort by date
            if copies:
                pairs.append((original.resolve(), copies[-1].resolve()))
    return pairs
