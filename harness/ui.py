"""The robot face and device panel, served to a browser on the same machine (ADR-027).

``UiState`` turns event-log lines into what the page shows, so the UI sees exactly what the logs
record and adds no second path through the pipeline. ``UiServer`` sends that state over
server-sent events. The page is one self-contained file with no outside requests, so the face
still works when the network does not. The Spotify player is a separate file, loaded only when
``ui.spotify_player`` is on (ADR-031).

Lights and the thermostat are read from the same JSON files their mock servers write. The
controls are the mic mute, the music buttons, a tap on a light to turn it on or off, the
thermostat's step buttons, and the agent picker and builder (ADR-038, ADR-039). A tap runs its
tool through ``ToolPolicy.run_from_screen``, which refuses anything the voice path would hold
or ask about, so the screen never skips a question.

Two cards follow the work itself. The question card shows what the agent is waiting for, in the
words of the read-back, with what to say and the undo countdown. The project card shows the
folder being built, the files written, and the published link (ADR-051).

The page gets two kinds of server-sent event: the state, whenever it changes, and the chat
history, only when a turn is added. Streaming reply text so never resends the history.

    uv run python -m harness.ui --demo     # every expression in turn, no bot, no spend
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from harness.agents import Agent, AgentError, AgentStore
from harness.config import REPO_ROOT, load_config
from servers.tasks.music.backends import MusicError
from servers.tasks.lights.server import DEFAULT as DEFAULT_LIGHTS
from servers.tasks.thermostat.server import DEFAULT as DEFAULT_THERMOSTAT

PAGE = Path(__file__).with_name("ui_page.html")
PLAYER_SCRIPT = Path(__file__).with_name("ui_spotify.js")
MOOD_HOLD_S = 3.0
HISTORY_TURNS = 40
HISTORY_CHARS = 600
SAY_MAX_CHARS = 500  # the typed fallback (ADR-055)
BUSY_ACTIVITIES = ("thinking", "working", "speaking")  # a reply is still being made
TIMERS_SHOWN = 4
# The screen's music buttons. Every tool a tap may run is in tool_policy.SCREEN_TOOLS (ADR-038).
MUSIC_BUTTONS = {"pause": "stop_music", "play": "resume_music", "next": "next_track"}
THERMOSTAT_STEP_C = 0.5
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
SORRY_WORDS = ("sorry", "i can't", "i cannot", "i couldn't", "unfortunately")
ANGRY_DECISIONS = {"denied_guard", "denied_contained", "contained"}
ASKING_DECISIONS = {"hold_needs_confirmation", "read_back"}
STEP_LABELS = {
    "write_file": "Writing {path}",
    "export_pdf": "Printing {path}",
    "edit_file": "Editing {path}",
    "read_file": "Reading {path}",
    "list_files": "Looking through files",
    "grep": "Searching files",
    "bash": "Running a command",
    "serve": "Managing a service",
    "open_in_browser": "Opening {path}",
    "publish_site": "Publishing {site}",
    "open_published_site": "Opening {site}",
    "search": "Searching the web",
    "local_search": "Searching your documents",
    "search_document": "Searching {path}",
    "read_document": "Reading {path}",
    "list_documents": "Looking through your documents",
    "fetch_content": "Reading a web page",
    "get_weather": "Checking the weather",
    "send_message": "Sending a message",
    "call_contact": "Placing a call",
    "set_light": "Changing the lights",
    "set_thermostat": "Changing the thermostat",
}

# The question card and the project card (ADR-051). The card reads the project folder itself, so
# a project reopened in a later session shows its files too, not only its link (ADR-060).
BUILD_TOOLS = {"write_file", "edit_file", "export_table", "export_pdf"}
PROJECT_TOOLS = BUILD_TOOLS | {"check_page", "open_in_browser", "publish_site"}
# Opening a project shows its card at once: reading a file in it, or opening its page by name.
LOOK_TOOLS = {"read_file"}
OPEN_BY_NAME = {"open_published_site": "site", "open_served_page": "name"}
FILES_SHOWN = 6
PROJECT_FILES_SCANNED = 500  # a folder this big is still one cheap listing
TITLE_TAG = re.compile(r"<title>([^<]{1,120})</title>", re.I)
MAIN_FIRST = (".html", ".js", ".json", ".css", ".py", ".md")
# Files made to hand over (ADR-062): the card lists them in their own row, newest first.
EXPORT_KINDS = (".pdf", ".csv", ".xlsx")
EXPORTS_SHOWN = 4
HOLD_ENDED = {"committed", "committed_mock", "commit_failed", "undone", "denied_user", "denied_timeout", "denied_no_answer",
              "dropped_unannounced", "superseded", "timeout", "tool_error"}  # fmt: skip
# Only a link a real publish returned is shown, and only on GitHub Pages.
PAGES_URL = re.compile(r"https://[a-z0-9-]+\.github\.io/[A-Za-z0-9._/-]*")


def project_folder(path: str) -> str:
    """The project a workspace path belongs to: its top folder. A loose file is not a project."""
    folder, _, _ = str(path or "").strip("/").rpartition("/")
    top = folder.split("/")[0]
    return "" if top.startswith(".") or top in ("", "..") else top


def project_summary(workspace: Path, folder: str) -> dict:
    """What the project card shows from disk: the page title, the main files, how many there are,
    and when it last changed. Hidden files and .versions are left out."""
    root = workspace / folder
    files: list[tuple[str, float]] = []
    if root.is_dir() and not root.is_symlink():
        for i, p in enumerate(root.rglob("*")):
            if i >= PROJECT_FILES_SCANNED:
                break
            rel = p.relative_to(root)
            if p.is_file() and not any(part.startswith(".") for part in rel.parts):
                files.append((str(rel), p.stat().st_mtime))
    def rank(item: tuple[str, float]) -> tuple:
        name = item[0]
        kind = next((i for i, ext in enumerate(MAIN_FIRST) if name.lower().endswith(ext)), len(MAIN_FIRST))
        return (name != "index.html", "/" in name, kind, name)
    title = ""
    index = root / "index.html"
    if index.is_file():
        with contextlib.suppress(OSError):
            if m := TITLE_TAG.search(index.read_text(errors="replace")[:20_000]):
                title = " ".join(m.group(1).split())[:60]
    newest = max((t for _, t in files), default=0.0)
    exports = [n for n, _ in sorted(files, key=lambda f: -f[1]) if n.lower().endswith(EXPORT_KINDS)]
    made = [f for f in files if not f[0].lower().endswith(EXPORT_KINDS)]
    return {"title": title, "exports": exports[:EXPORTS_SHOWN],
            "files": [n for n, _ in sorted(made, key=rank)[:FILES_SHOWN]],
            "count": len(files), "updated": time.strftime("%H:%M", time.localtime(newest)) if newest else ""}


def step_label(tool: str, args: dict | None) -> str:
    template = STEP_LABELS.get(tool)
    if template is None:
        return tool.replace("_", " ").capitalize()
    with contextlib.suppress(KeyError):
        return template.format(**(args or {}))
    return template.partition(" ")[0]


def _parse(result: Any) -> dict:
    """Tool results arrive as dicts or as JSON text, depending on the path they took."""
    if isinstance(result, dict):
        return result
    with contextlib.suppress(TypeError, ValueError):
        parsed = json.loads(result)
        if isinstance(parsed, dict):
            return parsed
    return {}


def _read_json(path: Path, default: dict) -> dict:
    with contextlib.suppress(OSError, ValueError):
        return json.loads(path.read_text())
    return default


class _FileCache:
    """Re-read a JSON file only when it changes: the state is polled ten times a second."""

    def __init__(self):
        self._seen: dict[Path, tuple[tuple[float, int] | None, dict]] = {}

    def read(self, path: Path, default: dict) -> dict:
        try:
            st = path.stat()
            key = (st.st_mtime, st.st_size)
        except OSError:
            key = None
        cached = self._seen.get(path)
        if cached and cached[0] == key:
            return cached[1]
        value = _read_json(path, default) if key else default
        self._seen[path] = (key, value)
        return value


_files = _FileCache()


INGEST_STALE_S = 300  # a fast pass that has not written for this long has stopped


def ingest_line(progress: dict, now: float) -> str:
    """One progress line for the document ingest (ADR-052), or nothing when there is nothing to say."""
    if not progress or now - progress.get("updated", 0) > INGEST_STALE_S and progress.get("running"):
        return ""
    if progress.get("running"):
        return f"Reading documents: {progress.get('files_done', 0)} of {progress.get('files_total', 0)} files"
    waiting = progress.get("vision_waiting", 0)
    if waiting and progress.get("vision_refused"):
        return f"{waiting} scanned pages unread: vision budget used"
    if waiting:
        return f"Reading {waiting} scanned pages"
    return ""


def read_devices(data_dir: Path, now: float) -> dict:
    timers = _files.read(data_dir / "clock.json", {})
    pending = sorted((i for i in timers.values() if i["fires_at"] > now), key=lambda i: i["fires_at"])
    return {
        "lights": list(_files.read(data_dir / "lights.json", DEFAULT_LIGHTS).values()),
        "thermostat": _files.read(data_dir / "thermostat.json", DEFAULT_THERMOSTAT),
        "timers": [{"kind": i["kind"], "label": i["label"], "fires_at": i["fires_at"],
                    "created_at": i.get("created_at")} for i in pending[:TIMERS_SHOWN]],  # fmt: skip
        "timers_more": max(0, len(pending) - TIMERS_SHOWN),
        "ingest": ingest_line(_files.read(data_dir / "ingest_progress.json", {}), now),
    }


class UiState:
    """What the page shows. ``activity`` is what the agent is doing, ``mood`` how that went."""

    def __init__(self, data_dir: Path, clock: Callable[[], float] = time.monotonic):
        self._data_dir = data_dir
        self._clock = clock
        self.activity = "idle"   # idle | listening | thinking | working | asking | speaking
        self.mood = "neutral"    # neutral | happy | sad | angry
        self._mood_until = 0.0
        self.muted = False
        self.step = ""
        self.heard = ""
        self.said = ""
        self.music = {"playing": False, "now_playing": ""}
        self.spotify_player = False
        self.voice_down = False
        self.network_down = False   # set and cleared only by the network events (ADR-037)
        self._new_reply = True
        self._awaiting_answer = False
        self.agent: dict = {"id": "generalist", "name": "VIA: Generalist", "color": "#7fd3ee", "kind": "generalist",
                            "model": "direct"}
        self.screen_tools: list[str] = []  # what a tap may run in this session; set by the bot
        self.switching = ""
        self.history: deque[dict] = deque(maxlen=HISTORY_TURNS)
        self.history_version = 0
        self._reply_open = False
        self.ask: dict | None = None    # the held action waiting on the user, for the question card
        self.work: dict | None = None   # the project being built, for the project card
        self._check_folder = ""         # the project whose check_page is running
        self._asked: tuple[str, str] | None = None  # the confirmed question, shown again in the undo window

    def set_agent(self, agent: Agent, *, announce: bool = False) -> None:
        self.agent = {"id": agent.id, "name": agent.name, "color": agent.color, "kind": agent.kind,
                      "model": agent.model}
        self.switching = ""
        if announce:
            self._add("system", f"Now talking to {agent.name}")

    # Chat history: one entry per user turn and per reply. A reply is committed when it ends,
    # so the history event goes out once a turn, not once a token.

    def _add(self, who: str, text: str) -> None:
        self._end_reply()
        if text.strip():
            self.history.append({"who": who, "text": text.strip()[:HISTORY_CHARS]})
            self.history_version += 1

    def _end_reply(self) -> None:
        if self._reply_open:
            self._reply_open = False
            self.history_version += 1

    def _set_mood(self, mood: str) -> None:
        self.mood = mood
        self._mood_until = self._clock() + MOOD_HOLD_S

    def on_text(self, text: str) -> None:
        """Reply text as it streams from the LLM, for the caption and the tone of the face."""
        if self._new_reply:
            self._new_reply = False
            self.said = ""
            self._end_reply()
            self.history.append({"who": "agent", "text": ""})
            self._reply_open = True
        self.said += text
        if self._reply_open and self.history:
            self.history[-1]["text"] = self.said.strip()[:HISTORY_CHARS]
        if self.said.lstrip().lower().startswith(SORRY_WORDS):
            self._set_mood("sad")

    def _tool_end(self, name: str, result: Any) -> None:
        parsed = _parse(result)
        self.step = ""
        if parsed.get("status") in ("waiting_for_undo", "needs_confirmation"):
            return  # not run yet, so not a success or a failure
        self._build_end(name, parsed)
        failed = "error" in parsed or parsed.get("status") in ("denied", "not_done")
        self._set_mood("sad" if failed else "happy")
        if "now_playing" in parsed:
            self.music = {"playing": bool(parsed.get("playing", True)), "now_playing": parsed["now_playing"] or ""}
        elif name == "stop_music" and not failed:
            self.music["playing"] = False

    def _project(self, folder: str, state: str | None = None) -> None:
        """Follow ``folder`` on the card, read from disk, and set its state when one is given."""
        if not folder:
            return
        if not self.work or self.work["folder"] != folder:
            self.work = {"folder": folder, "state": "ready", "url": self._published_url(folder), "where": "",
                         "address": "", "seen": []}  # fmt: skip
        summary = project_summary(self._data_dir / "workspace", folder)
        if not summary["count"] and self.work["seen"]:  # not on this disk, as in the face's demo
            summary.update(files=self.work["seen"][-FILES_SHOWN:], count=len(self.work["seen"]))
        self.work.update(summary)
        if state:
            self.work["state"] = state

    def _published_url(self, folder: str) -> str:
        """The link this device last published the folder under, when its site has the same name."""
        try:
            sites = json.loads((self._data_dir / "published_sites.json").read_text())
        except (OSError, ValueError):
            return ""
        url = PAGES_URL.fullmatch(str(sites.get(folder, ""))) if isinstance(sites, dict) else None
        return url.group(0) if url else ""

    def _on_disk(self, folder: str) -> str:
        return folder if folder and (self._data_dir / "workspace" / folder).is_dir() else ""

    def _build(self, name: str, args: dict) -> None:
        """A tool that touches a project: the card follows that folder (ADR-051, ADR-060)."""
        if name in BUILD_TOOLS:
            path = str(args.get("path") or "").strip("/")
            folder = project_folder(path)
            if folder and self.work and self.work["folder"] == folder:
                name_in = path.split("/", 1)[1]
                self.work["seen"] = [f for f in self.work["seen"] if f != name_in] + [name_in]
            elif folder:
                self._project(folder)
                self.work["seen"] = [path.split("/", 1)[1]]
            self._project(folder, "building")
        elif name == "check_page":
            self._check_folder = project_folder(args.get("path", ""))
            self._project(self._check_folder)
        elif name == "open_in_browser":
            path = str(args.get("path") or "").strip("/")
            self._project(project_folder(path) or self._on_disk(path))  # a file, or a project by name
        elif name in LOOK_TOOLS:
            self._project(self._on_disk(project_folder(args.get("path", ""))))
        elif name in OPEN_BY_NAME:
            self._project(self._on_disk(str(args.get(OPEN_BY_NAME[name]) or "")))
        elif name == "publish_site":
            self._project(str(args.get("folder") or "").strip("/").split("/")[0])
            if self.work:
                self.work["site"] = str(args.get("site") or "")
        elif name == "serve" and args.get("command"):
            folders = [project_folder(w) for w in str(args["command"]).split()]
            self._project(next((f for f in folders if f and (self._data_dir / "workspace" / f).is_dir()), ""))

    def _build_end(self, name: str, parsed: dict) -> None:
        """Results that move a project on: a check, and a service that is listening."""
        if not self.work:
            return
        if name == "check_page" and self._check_folder == self.work["folder"] and "ok" in parsed:
            self._project(self._check_folder, "checked" if parsed["ok"] else "fixing")
        elif name == "serve" and str(parsed.get("address", "")).startswith("http://127.0.0.1:"):
            self.work.update(state="served", where="served", address=str(parsed["address"])[:80])

    def _hold(self, rec: dict) -> None:
        """The question card follows the tool policy's own events, never the model's words."""
        decision, tool = rec.get("decision", ""), rec.get("tool", "")
        if decision == "hold_confirm":
            self.ask = {"tool": tool, "kind": "confirm", "text": "", "until": 0}
        elif decision == "read_back" and self.ask and self.ask["tool"] == tool:
            self.ask["text"] = str(rec.get("text", ""))[:HISTORY_CHARS]
        elif decision == "undo_window_open":
            asked = self._asked if self._asked and self._asked[0] == tool else (tool, step_label(tool, {}))
            self.ask = {"tool": tool, "kind": "undo", "text": asked[1], "until": time.time() + float(rec.get("undo_s") or 0)}
        elif decision == "confirmed" and self.ask and self.ask["tool"] == tool:
            self._asked = (tool, self.ask["text"].removesuffix(" Should I do that?").removesuffix(" Should I send it?"))
            self.ask = None  # the undo window opens once the reply has played
        elif decision in HOLD_ENDED and self.ask and self.ask["tool"] == tool:
            self.ask = None
        if decision in HOLD_ENDED and self._asked and self._asked[0] == tool:
            self._asked = None
        if not self.work:
            return
        if decision == "committed" and tool == "publish_site":
            if url := PAGES_URL.search(str(rec.get("result", ""))):
                self._project(self.work["folder"], "published")
                self.work["url"] = url.group(0)
        elif decision == "committed_mock" and tool == "publish_site":
            self.work["state"] = "not_published"
        elif decision == "commit_failed" and tool == "publish_site":
            self.work["state"] = "failed"
        elif decision == "committed" and tool in ("open_in_browser", "open_served_page", "open_published_site"):
            where = {"open_in_browser": "screen", "open_served_page": "served", "open_published_site": "web"}[tool]
            self.work.update(state="opened", where=where)

    def on_event(self, rec: dict) -> None:
        event = rec["event"]
        if event in ("vad_onset", "user_turn_start", "interruption"):
            self.activity = "listening"
        elif event == "asr_final" or event == "user_text":
            self.heard = rec.get("text", "")
            self._add("user", self.heard)
            self._new_reply = True
            self.step = ""
            self.activity = "thinking"
        elif event == "llm_request":
            if self.activity != "speaking":
                self.activity = "thinking"
        elif event == "tool_call_start":
            self._end_reply()
            self.activity = "working"
            self.step = step_label(rec.get("name", ""), rec.get("args"))
            self._new_reply = True
            self._build(rec.get("name", ""), rec.get("args") or {})
        elif event == "tool_call_end":
            self._tool_end(rec.get("name", ""), rec.get("result"))
            self.activity = "thinking"
        elif event == "tool_policy":
            decision = rec.get("decision", "")
            self._hold(rec)
            if decision in ANGRY_DECISIONS:
                self._set_mood("angry")
            elif decision in ASKING_DECISIONS or decision == "hold_confirm":
                self._awaiting_answer = True
                self.activity = "asking"
                command = (rec.get("args") or {}).get("command")
                if command:  # the read-back is in plain words, so the screen shows the exact text
                    self.step = f"Asking to run: {command}"
            elif decision == "confirmed" or decision.startswith("denied"):
                self._awaiting_answer = False
        elif event == "first_audio_out":
            self.activity = "speaking"
            self.voice_down = False
        elif event == "audio_silent":
            self._end_reply()
            if self.activity == "speaking":
                self.activity = "asking" if self._awaiting_answer else "idle"
        elif event in ("pipeline_error", "spend_cap_reached", "reply_timeout"):
            self._set_mood("sad")
            self.activity = "idle"
        elif event == "tts_failed":
            # The spoken phrases need TTS too, so the screen is the only way left to say so.
            self.voice_down = True
            self.activity = "idle"
        elif event == "network_lost":
            self.network_down = True
            self.activity = "idle"
        elif event == "network_restored":
            self.network_down = False
        elif event == "mic_mute":
            self.muted = bool(rec.get("muted"))
        elif event == "timer_due":
            self.said = rec.get("phrase", "")
            self._add("agent", self.said)
            self._set_mood("happy")

    def face(self) -> str:
        """The expression to draw: one of the mood faces, or a face for the current activity."""
        if self.muted:
            return "muted"
        if self.activity in ("listening", "thinking", "working", "asking"):
            return self.activity
        if self.voice_down or self.network_down:
            return "sad"
        return self.mood if self._clock() < self._mood_until else "neutral"

    def snapshot(self) -> dict:
        return {
            "face": self.face(),
            "activity": self.activity,
            "talking": self.activity == "speaking",
            "muted": self.muted,
            "voice_down": self.voice_down,
            "network_down": self.network_down,
            "step": self.step,
            "heard": self.heard,
            "said": self.said,
            "music": self.music,
            "spotify_player": self.spotify_player,
            "agent": self.agent,
            "switching": self.switching,
            "screen_tools": self.screen_tools,
            "history_version": self.history_version,
            "ask": self.ask,
            "work": self.work,
            **read_devices(self._data_dir, time.time()),
        }

    def history_snapshot(self) -> list[dict]:
        done = list(self.history)
        if self._reply_open and done:
            done = done[:-1]  # the reply still streaming shows in the caption instead
        return done


class UiServer:
    """Serves the page and pushes state to it. Binds to this machine unless told otherwise."""

    def __init__(self, state: UiState, host: str = "127.0.0.1", port: int = 8770):
        self.state = state
        self.host = host
        self.port = port
        self.on_mute: Callable[[], object] | None = None
        self.spotify_token: Callable[[], str] | None = None   # set only when the player is on
        self.on_player_status: Callable[[str, str], object] | None = None
        # Set by the bot for one session: runs a tapped tool through the tool policy.
        self.on_screen_tool: Callable[[str, dict], Awaitable[dict]] | None = None
        # Set by the bot for one session: a typed line, taken like a final transcript (ADR-055).
        self.on_say: Callable[[str], Awaitable[None]] | None = None
        # Set by the bot for one session: ends it so the next one starts with the new agent.
        self.on_switch: Callable[[], Awaitable[None]] | None = None
        self.agents: AgentStore | None = None
        self._clients: set[asyncio.Queue] = set()
        self._runner: web.AppRunner | None = None
        self._pump: asyncio.Task | None = None

    def _app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._page)
        app.router.add_get("/events", self._events)
        app.router.add_post("/api/mute", self._mute)
        app.router.add_post("/api/say", self._say)
        app.router.add_get("/spotify-player.js", self._player_script)
        app.router.add_get("/api/spotify-token", self._token)
        app.router.add_post("/api/spotify-status", self._player_status)
        app.router.add_post("/api/spotify-track", self._player_track)
        app.router.add_post("/api/music", self._music)
        app.router.add_post("/api/light", self._light)
        app.router.add_post("/api/thermostat", self._thermostat)
        app.router.add_get("/api/agents", self._agents)
        app.router.add_post("/api/agents/active", self._choose_agent)
        app.router.add_post("/api/agents/save", self._save_agent)
        app.router.add_post("/api/agents/delete", self._delete_agent)
        return app

    async def _page(self, _request: web.Request) -> web.FileResponse:
        return web.FileResponse(PAGE, headers={"Cache-Control": "no-store"})

    async def _events(self, request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
        await response.prepare(request)
        queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        self._clients.add(queue)
        try:
            await response.write(self._frame(self.state.snapshot()))
            await response.write(self._frame(self.state.history_snapshot(), "history"))
            while (frame := await queue.get()) is not None:  # None: the server is stopping
                await response.write(frame)
        except (ConnectionResetError, asyncio.CancelledError):
            return response
        finally:
            self._clients.discard(queue)

    def _same_site_only(self, request: web.Request) -> None:
        # A page on another site must not be able to reach these from this browser.
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            raise web.HTTPForbidden(text="wrong origin")
        if request.host.partition(":")[0] not in LOCAL_HOSTS:  # a rebound domain name lands here
            raise web.HTTPForbidden(text="wrong host")

    async def _player_script(self, _request: web.Request) -> web.FileResponse:
        if self.spotify_token is None:
            raise web.HTTPNotFound()
        return web.FileResponse(PLAYER_SCRIPT, headers={"Cache-Control": "no-store"})

    async def _token(self, request: web.Request) -> web.Response:
        self._same_site_only(request)
        if self.spotify_token is None:
            raise web.HTTPNotFound()
        try:
            token = await asyncio.to_thread(self.spotify_token)
        except MusicError as e:
            raise web.HTTPServiceUnavailable(text=str(e)) from e
        return web.json_response({"token": token}, headers={"Cache-Control": "no-store"})

    async def _player_status(self, request: web.Request) -> web.Response:
        self._same_site_only(request)
        if self.spotify_token is None:
            raise web.HTTPNotFound()
        body = await request.json()
        if self.on_player_status:
            self.on_player_status(str(body.get("state", ""))[:40], str(body.get("detail", ""))[:200])
        return web.json_response({})

    async def _player_track(self, request: web.Request) -> web.Response:
        """What the player itself says it is playing, so track changes show without a tool call."""
        self._same_site_only(request)
        if self.spotify_token is None:
            raise web.HTTPNotFound()
        body = await request.json()
        self.state.music = {"playing": bool(body.get("playing")), "now_playing": str(body.get("now_playing", ""))[:200]}
        return web.json_response({})

    async def _tap(self, tool: str, args: dict) -> web.Response:
        """Run a tapped tool through the tool policy, as if asked by voice."""
        if self.on_screen_tool is None:
            raise web.HTTPConflict(text="no session is running")
        result = await self.on_screen_tool(tool, args)
        self.state._tool_end(tool, result)
        return web.json_response({"result": result})

    async def _body(self, request: web.Request) -> dict:
        self._same_site_only(request)
        with contextlib.suppress(ValueError):
            body = await request.json()
            if isinstance(body, dict):
                return body
        raise web.HTTPBadRequest(text="expected a JSON object")

    async def _music(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        tool = MUSIC_BUTTONS.get(str(body.get("action")))
        if tool is None:
            raise web.HTTPBadRequest(text="unknown action")
        return await self._tap(tool, {})

    async def _light(self, request: web.Request) -> web.Response:
        """A tap on a light: the page sends the room and whether it should be on."""
        body = await self._body(request)
        return await self._tap("set_light", {"room": body.get("room"), "is_on": body.get("is_on")})

    async def _thermostat(self, request: web.Request) -> web.Response:
        """A step button: the page sends the new setpoint, and the policy checks its range and step."""
        body = await self._body(request)
        return await self._tap("set_thermostat", {"target_c": body.get("target_c")})

    def _store(self) -> AgentStore:
        if self.agents is None:
            raise web.HTTPNotFound(text="agents are off for this run")
        return self.agents

    async def _agents(self, request: web.Request) -> web.Response:
        self._same_site_only(request)
        store = self._store()
        return web.json_response({
            "agents": [a.public() for a in store.all().values()],
            "active": self.state.agent["id"],
            "picks": store.picks(),
            "colors": store.colors,
            "models": store.models(),
            "documents": await asyncio.to_thread(store.document_choices),
        }, headers={"Cache-Control": "no-store"})  # fmt: skip

    async def _choose_agent(self, request: web.Request) -> web.Response:
        self._same_site_only(request)
        body = await request.json()
        try:
            agent = self._store().set_active(str(body.get("id", "")), str(body.get("model") or "") or None)
        except AgentError as e:
            raise web.HTTPBadRequest(text=str(e)) from e
        if (agent.id, agent.model) != (self.state.agent["id"], self.state.agent.get("model")):
            if self.on_switch:
                self.state.switching = agent.name
                await self.on_switch()
            else:  # no session to restart (the demo): show the pick at once
                self.state.set_agent(agent, announce=True)
        return web.json_response({"active": agent.id})

    async def _save_agent(self, request: web.Request) -> web.Response:
        self._same_site_only(request)
        body = await request.json()
        try:
            agent = self._store().save(body if isinstance(body, dict) else {})
        except AgentError as e:
            raise web.HTTPBadRequest(text=str(e)) from e
        return web.json_response({"agent": agent.public()})

    async def _delete_agent(self, request: web.Request) -> web.Response:
        self._same_site_only(request)
        body = await request.json()
        agent_id = str(body.get("id", ""))
        if agent_id == self.state.agent["id"]:
            raise web.HTTPBadRequest(text="switch to another agent before deleting this one")
        try:
            self._store().delete(agent_id)
        except AgentError as e:
            raise web.HTTPBadRequest(text=str(e)) from e
        return web.json_response({})

    async def _say(self, request: web.Request) -> web.Response:
        """The typed fallback (ADR-055): one line enters the turn where a heard one does, so the
        tool policy, the read-back, and the undo window apply to it unchanged."""
        body = await self._body(request)
        text = str(body.get("text", "")).strip()
        if not text:
            raise web.HTTPBadRequest(text="type something first")
        if len(text) > SAY_MAX_CHARS:
            raise web.HTTPBadRequest(text=f"at most {SAY_MAX_CHARS} characters")
        if self.on_say is None:
            raise web.HTTPConflict(text="no session is running")
        if self.state.activity in BUSY_ACTIVITIES:
            raise web.HTTPConflict(text="still answering, try again when it is done")
        self.state.activity = "thinking"  # a second Send before the turn starts is refused too
        await self.on_say(text)
        return web.json_response({"ok": True})

    async def _mute(self, request: web.Request) -> web.Response:
        self._same_site_only(request)
        if self.on_mute is None:
            raise web.HTTPConflict(text="this run has no mic")
        self.on_mute()
        return web.json_response({"muted": self.state.muted})

    @staticmethod
    def _frame(data: dict | list, event: str = "") -> bytes:
        head = f"event: {event}\n" if event else ""
        return f"{head}data: {json.dumps(data)}\n\n".encode()

    def _broadcast(self, frame: bytes) -> None:
        for queue in self._clients:
            if queue.full():  # a stalled page catches up on the next change
                queue.get_nowait()
            queue.put_nowait(frame)

    async def _send_changes(self, every_s: float = 0.1) -> None:
        last = None
        last_history = self.state.history_version
        while True:
            if self._clients:  # nothing to build while no page is open
                snapshot = self.state.snapshot()
                if snapshot["history_version"] != last_history:
                    last_history = snapshot["history_version"]
                    self._broadcast(self._frame(self.state.history_snapshot(), "history"))
                if snapshot != last:
                    last = snapshot
                    self._broadcast(self._frame(snapshot))
            await asyncio.sleep(every_s)

    async def start(self) -> None:
        self._runner = web.AppRunner(self._app())
        await self._runner.setup()
        await web.TCPSite(self._runner, self.host, self.port).start()
        self._pump = asyncio.create_task(self._send_changes())

    async def stop(self) -> None:
        # Wake every open page's stream so cleanup does not wait out its 60 s shutdown timeout.
        for queue in self._clients:
            while queue.full():
                queue.get_nowait()
            queue.put_nowait(None)
        if self._pump:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
        if self._runner:
            await self._runner.cleanup()


DEMO_SCRIPT: list[tuple[float, str, dict]] = [
    (2.5, "vad_onset", {}),
    (2.0, "asr_final", {"text": "Build me a website about my robot."}),
    (1.5, "tool_call_start", {"name": "write_file", "args": {"path": "robot/plan.md"}}),
    (1.0, "tool_call_end", {"name": "write_file", "result": {"path": "robot/plan.md", "bytes": 300}}),
    (0.5, "tool_call_start", {"name": "write_file", "args": {"path": "robot/index.html"}}),
    (2.5, "tool_call_end", {"name": "write_file", "result": {"path": "robot/index.html", "bytes": 2048}}),
    (0.2, "first_audio_out", {}),
    (4.0, "audio_silent", {}),
    (2.0, "asr_final", {"text": "Publish it."}),
    (1.0, "tool_call_start", {"name": "publish_site", "args": {"folder": "robot", "site": "robot"}}),
    (0.1, "tool_policy", {"tool": "publish_site", "decision": "hold_confirm", "undo_s": 5.0}),
    (0.1, "tool_policy", {"tool": "publish_site", "decision": "read_back", "text": "Publish the folder robot on the public web as robot. Anyone with the link can see it. Should I do that?"}),
    (0.1, "tool_call_end", {"name": "publish_site", "result": {"status": "needs_confirmation"}}),
    (0.1, "first_audio_out", {}),
    (4.0, "audio_silent", {}),
    (3.0, "asr_final", {"text": "Yes."}),
    (0.1, "tool_policy", {"tool": "publish_site", "decision": "confirmed", "text": "Yes."}),
    (1.5, "tool_policy", {"tool": "publish_site", "decision": "undo_window_open", "undo_s": 5.0}),
    (5.0, "tool_policy", {"tool": "publish_site", "decision": "committed", "result": '{"published": true, "url": "https://example.github.io/sites/robot/"}'}),
    (0.2, "first_audio_out", {}),
    (4.0, "audio_silent", {}),
    (4.0, "tool_call_start", {"name": "bash", "args": {"command": "rm -rf /"}}),
    (0.2, "tool_policy", {"decision": "denied_guard"}),
    (4.0, "tool_call_end", {"name": "bash", "result": {"status": "denied"}}),
    (4.0, "tool_policy", {"decision": "read_back"}),
    (4.0, "audio_silent", {}),
    (4.0, "pipeline_error", {"error": "demo"}),
    (4.0, "tts_failed", {"error": "demo"}),
    (3.0, "network_lost", {"stage": "llm", "host": "demo"}),
    (5.0, "network_restored", {"stages": ["llm"], "down_ms": 5000}),
    (5.0, "first_audio_out", {}),
    (2.0, "audio_silent", {}),
]
DEMO_LINES = {
    "Build me a website about my robot.": "All done. I wrote your robot a home page.",
    "Publish it.": "Publish the folder robot on the public web as robot. Should I do that?",
    "Yes.": "It's live at example dot github dot io.",
}


async def _demo(state: UiState, server: UiServer) -> None:
    def toggle() -> None:
        state.on_event({"event": "mic_mute", "muted": not state.muted})

    data = state._data_dir

    async def tap(tool: str, args: dict) -> dict:
        # The demo has no tool servers, so it writes the mock state files the way they do.
        if tool == "set_light":
            lights = _read_json(data / "lights.json", DEFAULT_LIGHTS)
            lights[args["room"]]["is_on"] = args["is_on"]
            (data / "lights.json").write_text(json.dumps(lights))
            return lights[args["room"]]
        if tool == "set_thermostat":
            thermo = _read_json(data / "thermostat.json", DEFAULT_THERMOSTAT) | {"target_c": args["target_c"]}
            (data / "thermostat.json").write_text(json.dumps(thermo))
            return thermo
        playing = tool != "stop_music"
        return {"playing": playing, "now_playing": "Demo Song by The Fakes" if playing else state.music["now_playing"]}

    async def say(text: str) -> None:
        async def reply() -> None:
            state.on_event({"event": "user_text", "text": text, "typed": True})
            await asyncio.sleep(1.0)
            state.on_event({"event": "first_audio_out"})
            state.on_text("This is the demo, so nothing looked that up. With the bot running, a typed line is a turn.")
            await asyncio.sleep(2.0)
            state.on_event({"event": "audio_silent"})

        asyncio.get_running_loop().create_task(reply())

    server.on_mute = toggle
    server.on_screen_tool = tap
    server.on_say = say
    state.screen_tools = ["next_track", "resume_music", "set_light", "set_thermostat", "stop_music"]
    while True:
        for wait, event, fields in DEMO_SCRIPT:
            await asyncio.sleep(wait)
            state.on_event({"event": event, **fields})
            if event == "first_audio_out":
                state.on_text(DEMO_LINES.get(state.heard, "All done."))


async def _serve_demo(host: str, port: int, data_dir: Path) -> None:
    state = UiState(data_dir)
    server = UiServer(state, host, port)
    server.agents = AgentStore(data_dir, load_config("mac").providers)
    state.set_agent(server.agents.active())
    await server.start()
    print(f"open http://{host}:{port}")
    try:
        await _demo(state, server)
    finally:
        await server.stop()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", required=True, help="cycle the expressions with no bot")
    ap.add_argument("--profile", choices=["mac", "pi"], default="mac")
    ap.add_argument("--data-dir", type=Path, help="read devices and agents from here instead of data/")
    ap.add_argument("--port", type=int, help="override the profile's port")
    args = ap.parse_args()
    cfg = load_config(args.profile).profile
    data = args.data_dir or REPO_ROOT / cfg["paths"]["data_dir"]
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_serve_demo(cfg["ui"]["host"], args.port or cfg["ui"]["port"], data))


if __name__ == "__main__":
    main()
