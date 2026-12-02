"""The second pass: read pages that are pictures, with Claude Haiku 5.5 vision (ADR-052).

The fast pass queues every scanned page, picture-only slide, and image file in the index's
``vision`` table. This pass renders each one, asks the model for its text and for any chart's
numbers, and indexes the reply under the same location with ``source = 'vision'``.

The stage is ``vision`` in configs/providers.yaml (off | fake | anthropic), overridden per run by
ME3_TOOL_STAGES. Live calls pass the ``anthropic_vision`` cap in bench/cost_ledger.py; a zero or
spent cap leaves the pages waiting. A page the agent asks for jumps the queue (``read_now``).
"""

from __future__ import annotations

import base64
import io
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Protocol

from bench.cost_ledger import CostLedger, SpendRefused
from servers import doc_index
from servers.common import _providers, ledger, tool_stage
from servers.documents import IMAGE_TYPES, PDFIUM, slide_pictures

PROVIDER = "anthropic_vision"
RENDER_DPI = 150
MAX_SIDE = 1568  # the long side the API keeps without scaling down
CONCURRENCY = 4
ATTEMPTS = 3
READ_TIMEOUT_S = 60.0  # a page takes a few seconds; the SDK's 10 minute default let a stalled call hold a thread
PROMPT = (
    "This is one page of a document. Write out all of its text, in reading order, as plain text. "
    "Keep numbers, dates, names, and table rows exactly as printed; put each table row on its own "
    "line with its column names. For a chart or diagram, say what it shows and list every labelled "
    "value. Do not add anything that is not on the page. If the page is blank, reply with nothing."
)

Image = tuple[bytes, str]  # data and media type


class Reader(Protocol):
    def read(self, images: list[Image], where: str) -> tuple[str, float]: ...


class FakeVision:
    """No network and no spend: tests and dry runs."""

    def __init__(self, texts: dict[str, str] | None = None):
        self.texts, self.calls = texts or {}, []

    def read(self, images: list[Image], where: str) -> tuple[str, float]:
        self.calls.append(where)
        return self.texts.get(where, f"Fake vision text for {where}."), 0.0


class AnthropicVision:
    """Haiku 5.5 with image input. ``client`` is injectable so tests never reach the network."""

    def __init__(self, books: CostLedger, model: str, max_tokens: int, prices: dict, client=None):
        self._ledger, self._model, self._max_tokens, self._prices = books, model, max_tokens, prices
        self._client = client

    def _get_client(self):
        if self._client is None:
            import anthropic  # only a live pass needs the SDK and the key

            self._client = anthropic.Anthropic(timeout=READ_TIMEOUT_S, max_retries=2)
        return self._client

    def read(self, images: list[Image], where: str) -> tuple[str, float]:
        self._ledger.authorize(PROVIDER)  # raises SpendRefused on a zero or spent cap
        content = [{"type": "image", "source": {"type": "base64", "media_type": mt,
                                                "data": base64.standard_b64encode(data).decode()}}
                   for data, mt in images]  # fmt: skip
        content.append({"type": "text", "text": PROMPT})
        response = self._get_client().messages.create(
            model=self._model, max_tokens=self._max_tokens, messages=[{"role": "user", "content": content}],
            thinking={"type": "disabled"}, output_config={"effort": "low"},  # copying text needs no reasoning
        )  # fmt: skip
        usage = response.usage
        usd_in = usage.input_tokens * self._prices["input_per_token"]
        usd_out = usage.output_tokens * self._prices["output_per_token"]
        self._ledger.record(PROVIDER, "vision_input_tokens", usage.input_tokens, usd_in, run_id="vision")
        self._ledger.record(PROVIDER, "vision_output_tokens", usage.output_tokens, usd_out, run_id="vision")
        if response.stop_reason == "refusal":
            return "", usd_in + usd_out
        text = "\n".join(b.text for b in response.content if b.type == "text").strip()
        return text, usd_in + usd_out


def reader() -> Reader | None:
    stage = tool_stage("vision")
    if stage == "fake":
        return FakeVision()
    if stage == "anthropic":
        cfg = _providers()
        p = cfg["providers"][PROVIDER]
        return AnthropicVision(ledger(), p["model"], p.get("max_tokens", 2048), cfg["prices"]["anthropic"])
    return None


def _jpeg(img) -> Image:
    img = img.convert("RGB")
    if max(img.size) > MAX_SIDE:
        img.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue(), "image/jpeg"


def images_for(path: Path, loc: str) -> list[Image]:
    """What the model sees for one queued unit."""
    kind = path.suffix.lower()
    if kind == ".pdf":
        import pypdfium2 as pdfium

        with PDFIUM:
            doc = pdfium.PdfDocument(path)
            try:
                page = doc[int(loc.removeprefix("page ")) - 1]
                picture = page.render(scale=RENDER_DPI / 72).to_pil()
            finally:
                doc.close()
        return [_jpeg(picture)]
    if kind == ".pptx":
        return slide_pictures(path, int(loc.removeprefix("slide ")))
    if kind in IMAGE_TYPES:
        from PIL import Image as PILImage

        return [_jpeg(PILImage.open(path))]
    return []


class VisionPass:
    """Works through the queue, best priority first, a few pages at a time."""

    def __init__(self, read: Reader, concurrency: int = CONCURRENCY):
        self.reader, self.concurrency = read, concurrency
        self.refused: str | None = None  # the cap's message once a call is refused
        self.read_ok = self.failures = 0
        self.last_error: str | None = None  # the latest failure, for the ingest command to report
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # The queue

    @staticmethod
    def bump(paths: list[str]) -> None:
        """Pages of documents the agent is looking at go first."""
        if not paths:
            return
        with doc_index.opened() as db:
            db.executemany("UPDATE vision SET priority = priority + 10 WHERE path = ? AND status = 'pending'",
                           [(p,) for p in paths])  # fmt: skip

    @staticmethod
    def _claim(db: sqlite3.Connection, path: str | None = None, loc: str | None = None) -> tuple[str, str] | None:
        db.execute("BEGIN IMMEDIATE")  # two docs servers never take the same page
        try:
            if path is None:
                row = db.execute("SELECT path, loc FROM vision WHERE status = 'pending' "
                                 "ORDER BY priority DESC, rowid LIMIT 1").fetchone()  # fmt: skip
            else:
                row = db.execute("SELECT path, loc FROM vision WHERE path = ? AND loc = ? AND status = 'pending'",
                                 (path, loc)).fetchone()  # fmt: skip
            if row:
                db.execute("UPDATE vision SET status = 'working' WHERE path = ? AND loc = ?", row)
            db.execute("COMMIT")
            return row
        except BaseException:
            db.execute("ROLLBACK")
            raise

    def _read(self, path: str, loc: str) -> None:
        """Read one claimed unit and index its text, or put it back."""
        try:
            images = images_for(Path(path), loc)
            text, _ = self.reader.read(images, f"{Path(path).name}, {loc}" if loc else Path(path).name)
        except SpendRefused as e:
            self.refused = str(e)
            self._stop.set()
            self._set(path, loc, "pending")
            return
        except Exception as e:  # noqa: BLE001, a bad page or a dropped connection: try it again later
            self.failures += 1
            self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
            with doc_index.opened() as db:
                db.execute("UPDATE vision SET attempts = attempts + 1, status = CASE WHEN attempts + 1 >= ? "
                           "THEN 'failed' ELSE 'pending' END WHERE path = ? AND loc = ?", (ATTEMPTS, path, loc))  # fmt: skip
            return
        with doc_index.opened() as db:
            if not db.execute("SELECT 1 FROM vision WHERE path = ? AND loc = ?", (path, loc)).fetchone():
                return  # the file changed while we read it
            title = db.execute("SELECT title FROM chunks WHERE path = ? LIMIT 1", (path,)).fetchone()
            title = title[0] if title else doc_index.doc_title(Path(path), "")
            db.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, 'vision', ?)",
                           ((path, title, section, loc, c) for section, c in doc_index.text_chunks(text)))  # fmt: skip
            db.execute("UPDATE vision SET status = 'done' WHERE path = ? AND loc = ?", (path, loc))
            sha = db.execute("SELECT sha FROM vision WHERE path = ? AND loc = ?", (path, loc)).fetchone()
        if sha and sha[0]:
            doc_index.remember_read(sha[0], loc, text)
        self.read_ok += 1

    @staticmethod
    def _set(path: str, loc: str, status: str) -> None:
        with doc_index.opened() as db:
            db.execute("UPDATE vision SET status = ? WHERE path = ? AND loc = ?", (status, path, loc))

    # One page now, for the agent

    @staticmethod
    def indexed_all(path: str) -> dict[str, str]:
        """Every unit of one document that an earlier pass read, by location."""
        with doc_index.opened() as db:
            rows = db.execute("SELECT c.loc, c.text FROM chunks c JOIN vision v ON v.path = c.path AND v.loc = c.loc "
                              "WHERE c.path = ? AND c.source = 'vision' AND v.status = 'done' ORDER BY c.rowid",
                              (path,)).fetchall()  # fmt: skip
        by_loc: dict[str, list[str]] = {}
        for loc, text in rows:
            by_loc.setdefault(loc, []).append(text)
        return {loc: _join(texts) for loc, texts in by_loc.items()}

    @staticmethod
    def indexed(path: str, loc: str) -> str | None:
        """What an earlier pass already read on this unit, whatever the stage is now."""
        with doc_index.opened() as db:
            state = db.execute("SELECT status FROM vision WHERE path = ? AND loc = ?", (path, loc)).fetchone()
            if not state or state[0] != "done":
                return None
            texts = db.execute("SELECT text FROM chunks WHERE path = ? AND loc = ? AND source = 'vision' "
                               "ORDER BY rowid", (path, loc)).fetchall()  # fmt: skip
        return _join([t for (t,) in texts])

    def read_now(self, path: str, loc: str, timeout_s: float = 45.0) -> str | None:
        """The vision text of one unit, reading it now if it is still queued. None if it cannot be had."""
        db = doc_index.connect()
        try:
            row = self._claim(db, path, loc)
        finally:
            db.close()
        if row:
            self._read(path, loc)
        deadline = time.monotonic() + timeout_s
        while True:
            with doc_index.opened() as db:
                state = db.execute("SELECT status FROM vision WHERE path = ? AND loc = ?", (path, loc)).fetchone()
                if state and state[0] == "done":
                    texts = db.execute("SELECT text FROM chunks WHERE path = ? AND loc = ? AND source = 'vision' "
                                       "ORDER BY rowid", (path, loc)).fetchall()  # fmt: skip
                    return _join([t for (t,) in texts])
            if not state or state[0] != "working" or time.monotonic() > deadline:
                return None
            time.sleep(0.2)  # another thread or server is reading it

    # The background pass

    def run_until_empty(self, limit: int | None = None) -> int:
        """Read every queued unit (or the first ``limit``), a few at a time. Returns how many were taken
        from the queue; ``read_ok`` and ``failures`` say how that went."""
        db = doc_index.connect()
        read = 0
        try:
            db.execute("UPDATE vision SET status = 'pending' WHERE status = 'working'")  # left by a stopped run
            db.commit()
            with ThreadPoolExecutor(self.concurrency) as pool:
                while not self._stop.is_set():
                    take = self.concurrency if limit is None else min(self.concurrency, limit - read)
                    batch = [r for r in (self._claim(db) for _ in range(take)) if r]
                    if not batch:
                        break
                    list(pool.map(lambda r: self._read(*r), batch))
                    read += len(batch)
                    doc_index.write_progress(running=False, vision_waiting=doc_index.vision_waiting(db),
                                             vision_refused=self.refused)  # fmt: skip
        finally:
            db.close()
        return read

    def start(self, idle_s: float = 5.0) -> None:
        """Keep reading in the background while the server runs; new pages come with new files."""
        if self._thread and self._thread.is_alive():
            return

        def loop() -> None:
            while not self._stop.is_set():
                self.run_until_empty()
                self._stop.wait(idle_s)

        self._thread = threading.Thread(target=loop, name="vision-pass", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def _join(texts: list[str]) -> str:
    """Chunks overlap by OVERLAP_CHARS; put the page back together without the repeats."""
    if not texts:
        return ""
    out = texts[0]
    for t in texts[1:]:
        out += t[doc_index.OVERLAP_CHARS :] if len(t) > doc_index.OVERLAP_CHARS else ""
    return out
