"""Recalculate a workbook whose formulas have no saved values (ADR-058).

A workbook written by a script, never opened in Excel, keeps its formulas but no results, so
openpyxl reads every computed cell as empty: totals, margins, dashboards, reorder lists. LibreOffice
headless recalculates it. The original file is never changed: the result goes to a cache under
$ME3_DATA_DIR/xlsx_recalc, keyed by the file's content and the day, because formulas such as
TODAY() change with the date, as they would in Excel.

With no LibreOffice the original is read as it is, and the gap is logged.
"""

from __future__ import annotations

import datetime as dt
import hashlib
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


def recalculated(path: Path, today: dt.date | None = None) -> tuple[Path, str | None]:
    """The file to read, and the day its values were computed for (None: read as saved)."""
    if not needs_recalc(path):
        return path, None
    day = (today or dt.date.today()).isoformat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    cached = cache_dir() / f"{digest}-{day}.xlsx"
    if cached.exists():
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
    for old in cache_dir().glob(f"{digest}-*.xlsx"):
        if old != cached:
            old.unlink(missing_ok=True)
    logger.info(f"{path.name}: recalculated with LibreOffice for {day}")
    return cached, day
