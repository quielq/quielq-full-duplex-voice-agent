"""The face follows the event log, and the page server stays on this machine (no bot, no audio)."""

import asyncio
import json

import aiohttp
import aiohttp.test_utils
import pytest

from harness.bot import SYSTEM_PROMPT
from harness.config import load_config
from servers.tasks.music.backends import PLAYER_NAME
from harness.ui import PAGE, PLAYER_SCRIPT, UiServer, UiState, read_devices, step_label


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def ui(tmp_path, clock):
    return UiState(tmp_path, clock)


def send(ui, event, **fields):
    ui.on_event({"event": event, **fields})


def test_a_turn_moves_through_the_faces(ui):
    assert ui.face() == "neutral"
    send(ui, "vad_onset")
    assert ui.face() == "listening"
    send(ui, "asr_final", text="turn on the lights")
    assert ui.face() == "thinking" and ui.heard == "turn on the lights"
    send(ui, "tool_call_start", name="write_file", args={"path": "site/index.html"})
    assert ui.face() == "working" and ui.step == "Writing site/index.html"
    send(ui, "tool_call_end", name="write_file", result={"bytes": 10})
    send(ui, "first_audio_out")
    assert ui.snapshot()["talking"] is True and ui.face() == "happy"
    send(ui, "audio_silent")
    assert ui.snapshot()["talking"] is False


def test_a_mood_fades_back_to_neutral(ui, clock):
    send(ui, "tool_call_end", name="get_time", result='{"time": "10:00"}')
    send(ui, "audio_silent")
    ui.activity = "idle"
    assert ui.face() == "happy"
    clock.now += 10
    assert ui.face() == "neutral"


@pytest.mark.parametrize("result", ['{"error": "no file"}', {"status": "denied"}, {"status": "not_done"}])
def test_a_failed_tool_looks_sad(ui, result):
    send(ui, "tool_call_end", name="read_file", result=result)
    ui.activity = "idle"
    assert ui.face() == "sad"


@pytest.mark.parametrize("status", ["waiting_for_undo", "needs_confirmation"])
def test_a_held_tool_is_not_a_success(ui, status):
    send(ui, "tool_call_end", name="bash", result={"status": status})
    ui.activity = "idle"
    assert ui.face() == "neutral"


def test_a_refused_command_looks_angry(ui):
    send(ui, "tool_policy", decision="denied_guard")
    assert ui.face() == "angry"


def test_a_spoken_question_waits_for_an_answer(ui):
    send(ui, "tool_policy", decision="read_back")
    assert ui.face() == "asking"


def test_the_face_keeps_waiting_after_the_question_has_played(ui):
    send(ui, "tool_policy", decision="read_back")
    send(ui, "first_audio_out")
    send(ui, "audio_silent")
    assert ui.face() == "asking"
    send(ui, "tool_policy", decision="confirmed")
    send(ui, "first_audio_out")
    send(ui, "audio_silent")
    assert ui.face() != "asking"


def test_an_apology_looks_sad(ui):
    ui.on_text("Sorry, ")
    ui.on_text("I missed that.")
    assert ui.face() == "sad" and ui.said == "Sorry, I missed that."


def test_a_voice_failure_stays_on_the_face_until_audio_plays(ui, clock):
    ui.on_event({"event": "tts_failed", "error": "quota_exceeded"})
    clock.now += 3600
    assert ui.face() == "sad" and ui.snapshot()["voice_down"]
    ui.on_event({"event": "first_audio_out"})
    ui.on_event({"event": "audio_silent"})
    assert ui.face() == "neutral" and not ui.snapshot()["voice_down"]


def test_a_new_turn_clears_the_last_reply(ui):
    ui.on_text("First.")
    send(ui, "asr_final", text="and then")
    ui.on_text("Second.")
    assert ui.said == "Second."


def test_mute_wins_over_everything(ui):
    send(ui, "vad_onset")
    send(ui, "mic_mute", muted=True)
    assert ui.face() == "muted"


def test_music_comes_from_tool_results(ui):
    send(ui, "tool_call_end", name="play_music", result={"playing": True, "now_playing": "Dive"})
    assert ui.music == {"playing": True, "now_playing": "Dive"}
    send(ui, "tool_call_end", name="stop_music", result={"playing": False})
    assert ui.music["playing"] is False


def test_devices_default_until_a_mock_server_writes(tmp_path):
    devices = read_devices(tmp_path, 0)
    assert {l["room"] for l in devices["lights"]} == {"bedroom", "kitchen", "living room"}
    assert devices["thermostat"]["target_c"] == 24.0
    (tmp_path / "thermostat.json").write_text(json.dumps({"target_c": 21.5, "mode": "cool"}))
    assert read_devices(tmp_path, 0)["thermostat"]["target_c"] == 21.5


def test_only_future_timers_show(tmp_path):
    (tmp_path / "clock.json").write_text(json.dumps({
        "a": {"kind": "timer", "label": "old", "fires_at": 5},
        "b": {"kind": "timer", "label": "tea", "fires_at": 50},
    }))  # fmt: skip
    assert [t["label"] for t in read_devices(tmp_path, 10)["timers"]] == ["tea"]


def test_a_step_label_survives_missing_arguments():
    assert step_label("write_file", {}) == "Writing"
    assert step_label("set_alarm", {}) == "Set alarm"


def test_the_page_makes_no_outside_requests():
    page = PAGE.read_text()
    assert "http://" not in page.replace('xmlns="http://www.w3.org/2000/svg"', "") and "https://" not in page


@pytest.mark.parametrize("profile", ["mac", "pi"])
def test_the_ui_stays_on_this_machine_by_default(profile):
    ui = load_config(profile).profile["ui"]
    assert ui["enabled"] is False and ui["host"] == "127.0.0.1"


def test_the_prompt_tells_the_model_to_finish_a_long_job():
    assert "keep calling tools until it is finished" in SYSTEM_PROMPT


async def _with_server(tmp_path, body):
    server = UiServer(UiState(tmp_path), port=0)
    await server.start()
    port = server._runner.addresses[0][1]
    try:
        async with aiohttp.ClientSession() as session:
            return await body(server, session, f"http://127.0.0.1:{port}")
    finally:
        await server.stop()


def test_the_page_and_first_state_are_served(tmp_path):
    async def body(_server, session, base):
        async with session.get(base + "/") as page:
            assert "Robot face" in await page.text()
        async with session.get(base + "/events") as stream:
            line = await asyncio.wait_for(stream.content.readline(), 5)
            assert json.loads(line.removeprefix(b"data: "))["face"] == "neutral"

    asyncio.run(_with_server(tmp_path, body))


def test_another_site_cannot_mute_the_mic(tmp_path):
    async def body(server, session, base):
        calls = []
        server.on_mute = lambda: calls.append(1)
        async with session.post(base + "/api/mute", headers={"Origin": "https://evil.example"}) as r:
            assert r.status == 403
        assert not calls
        async with session.post(base + "/api/mute") as r:
            assert r.status == 200
        assert calls == [1]

    asyncio.run(_with_server(tmp_path, body))


def test_mute_without_a_mic_says_so(tmp_path):
    async def body(_server, session, base):
        async with session.post(base + "/api/mute") as r:
            assert r.status == 409

    asyncio.run(_with_server(tmp_path, body))


async def _player_server(tmp_path, token=lambda: "short-token"):
    server = UiServer(UiState(tmp_path), port=0)
    server.spotify_token = token
    client = aiohttp.test_utils.TestClient(aiohttp.test_utils.TestServer(server._app()))
    await client.start_server()
    return server, client


async def test_the_player_routes_are_off_unless_the_player_is_on(tmp_path):
    client = aiohttp.test_utils.TestClient(aiohttp.test_utils.TestServer(UiServer(UiState(tmp_path))._app()))
    await client.start_server()
    try:
        assert (await client.get("/api/spotify-token")).status == 404
        assert (await client.get("/spotify-player.js")).status == 404
    finally:
        await client.close()


async def test_the_page_gets_a_token_and_nothing_else_does(tmp_path):
    _, client = await _player_server(tmp_path)
    try:
        r = await client.get("/api/spotify-token")
        assert r.status == 200 and (await r.json()) == {"token": "short-token"}
        assert r.headers["Cache-Control"] == "no-store"
        evil = await client.get("/api/spotify-token", headers={"Origin": "https://evil.example"})
        assert evil.status == 403
        rebound = await client.get("/api/spotify-token", headers={"Host": "evil.example:8770"})
        assert rebound.status == 403
    finally:
        await client.close()


async def test_the_player_reports_into_the_log(tmp_path):
    server, client = await _player_server(tmp_path)
    seen = []
    server.on_player_status = lambda state, detail: seen.append((state, detail))
    try:
        await client.post("/api/spotify-status", json={"state": "account_error", "detail": "needs Premium"})
        assert seen == [("account_error", "needs Premium")]
    finally:
        await client.close()


async def test_the_player_sets_what_the_panel_shows(tmp_path):
    server, client = await _player_server(tmp_path)
    try:
        await client.post("/api/spotify-track", json={"playing": True, "now_playing": "Let It Snow by Beegie Adair"})
        assert server.state.snapshot()["music"] == {"playing": True, "now_playing": "Let It Snow by Beegie Adair"}
        await client.post("/api/spotify-track", json={"playing": False, "now_playing": "Let It Snow by Beegie Adair"})
        assert server.state.music["playing"] is False
        evil = await client.post("/api/spotify-track", json={}, headers={"Origin": "https://evil.example"})
        assert evil.status == 403
    finally:
        await client.close()


def test_the_player_script_is_only_loaded_on_request():
    page = PAGE.read_text()
    assert "sdk.scdn.co" not in page and "s.spotify_player" in page
    script = PLAYER_SCRIPT.read_text()
    assert f'name: "{PLAYER_NAME}"' in script
    for control in ("player.pause", "player.resume", "player.nextTrack", "player.togglePlay", "player.seek"):
        assert control not in script


# The question card and the project card (ADR-051)


def test_the_question_card_shows_the_read_back_then_the_countdown(ui):
    send(ui, "tool_policy", tool="publish_site", decision="hold_confirm", undo_s=5.0)
    send(ui, "tool_policy", tool="publish_site", decision="read_back", text="Publish the folder me on the public web as me?")
    assert ui.snapshot()["ask"] == {"tool": "publish_site", "kind": "confirm",
                                     "text": "Publish the folder me on the public web as me?", "until": 0}
    send(ui, "tool_policy", tool="publish_site", decision="confirmed", text="yes")
    assert ui.snapshot()["ask"] is None
    send(ui, "tool_policy", tool="publish_site", decision="undo_window_open", undo_s=5.0)
    ask = ui.snapshot()["ask"]
    assert ask["kind"] == "undo" and ask["text"] == "Publish the folder me on the public web as me?" and ask["until"] > 0
    send(ui, "tool_policy", tool="publish_site", decision="committed", result="{}")
    assert ui.snapshot()["ask"] is None


@pytest.mark.parametrize("decision", ["undone", "denied_user", "denied_timeout", "denied_no_answer", "commit_failed"])
def test_the_question_card_closes_however_the_hold_ends(ui, decision):
    send(ui, "tool_policy", tool="send_message", decision="hold_confirm")
    send(ui, "tool_policy", tool="send_message", decision=decision)
    assert ui.ask is None


def test_another_tools_decision_leaves_the_question_alone(ui):
    send(ui, "tool_policy", tool="send_message", decision="hold_confirm")
    send(ui, "tool_policy", tool="cancel_timer", decision="committed", result="{}")
    assert ui.ask["tool"] == "send_message"


def _write(ui, path: str, text: str = "x") -> None:
    """A file on disk where the workspace server would write it, then the tool call the log has."""
    target = ui._data_dir / "workspace" / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    send(ui, "tool_call_start", name="write_file", args={"path": path})


def test_the_project_card_follows_files_and_the_published_link(ui):
    for path in ("me/plan.md", "me/index.html", "loose.txt"):
        _write(ui, path, "<title>My  page</title>" if path.endswith(".html") else "x")
    w = ui.work
    assert (w["folder"], w["title"], w["files"], w["count"], w["state"]) == ("me", "My page", ["index.html", "plan.md"], 2, "building")
    send(ui, "tool_call_start", name="publish_site", args={"folder": "me", "site": "quiel"})
    send(ui, "tool_policy", tool="publish_site", decision="committed",
         result='{"published": true, "url": "https://quielq.github.io/me3-sites/quiel/", "files": 1}')
    assert ui.snapshot()["work"]["url"] == "https://quielq.github.io/me3-sites/quiel/"
    assert ui.work["state"] == "published"


def test_a_project_reopened_later_shows_its_files_not_only_its_link(ui):
    """Dec 4: a session that started by publishing an old project showed only the folder and link."""
    folder = ui._data_dir / "workspace" / "dash"
    (folder / ".versions").mkdir(parents=True)
    for name in ("index.html", "app.js", "data.js", "style.css", "notes.md", ".versions/old.js"):
        (folder / name).write_text("<title>7-Eleven Dashboard</title>" if name == "index.html" else "x")
    send(ui, "tool_call_start", name="publish_site", args={"folder": "dash", "site": "dash"})
    w = ui.work
    assert w["title"] == "7-Eleven Dashboard" and w["count"] == 5 and w["files"][0] == "index.html"
    assert ".versions/old.js" not in w["files"] and w["updated"]


def test_exported_files_get_their_own_row_on_the_card(ui):
    """A PDF or a sheet is made to hand over, so the card names it apart from the page's files (ADR-062)."""
    folder = ui._data_dir / "workspace" / "mart"
    folder.mkdir(parents=True)
    for name in ("index.html", "app.js", "inventory.csv", "tables.xlsx"):
        (folder / name).write_text("x")
    send(ui, "tool_call_start", name="export_pdf", args={"page": "mart/index.html", "path": "mart/dashboard.pdf"})
    (folder / "dashboard.pdf").write_text("%PDF")
    send(ui, "tool_call_start", name="read_file", args={"path": "mart/app.js"})
    w = ui.work
    assert w["folder"] == "mart" and w["exports"][0] == "dashboard.pdf"
    assert set(w["exports"]) == {"dashboard.pdf", "inventory.csv", "tables.xlsx"}
    assert w["files"] == ["index.html", "app.js"] and w["count"] == 5
    assert 'id="work-exports"' in PAGE.read_text()


def test_the_card_moves_through_check_open_serve_and_a_mock_publish(ui):
    (ui._data_dir / "workspace" / "shop").mkdir(parents=True)
    send(ui, "tool_call_start", name="export_table", args={"sql": "SELECT 1", "path": "shop/data.js"})
    assert ui.work["folder"] == "shop" and ui.work["state"] == "building"
    send(ui, "tool_call_start", name="check_page", args={"path": "shop/index.html"})
    send(ui, "tool_call_end", name="check_page", result='{"ok": false, "problems": ["no title"]}')
    assert ui.work["state"] == "fixing"
    send(ui, "tool_call_start", name="check_page", args={"path": "shop/index.html"})
    send(ui, "tool_call_end", name="check_page", result='{"ok": true, "problems": []}')
    assert ui.work["state"] == "checked"
    send(ui, "tool_call_start", name="open_in_browser", args={"path": "shop/index.html"})
    send(ui, "tool_policy", tool="open_in_browser", decision="committed", result='{"opened": "index.html"}')
    assert (ui.work["state"], ui.work["where"]) == ("opened", "screen")
    send(ui, "tool_call_start", name="serve", args={"action": "start", "name": "web", "command": "python3 shop/server.py"})
    send(ui, "tool_call_end", name="serve", result='{"name": "web", "address": "http://127.0.0.1:55281/"}')
    assert (ui.work["state"], ui.work["address"]) == ("served", "http://127.0.0.1:55281/")
    send(ui, "tool_call_start", name="publish_site", args={"folder": "shop", "site": "shop"})
    send(ui, "tool_policy", tool="publish_site", decision="committed_mock", result='{"mock": true}')
    assert ui.work["state"] == "not_published" and ui.work["url"] == ""


def test_only_a_pages_link_from_a_real_publish_is_shown(ui):
    _write(ui, "me/index.html")
    send(ui, "tool_policy", tool="publish_site", decision="committed", result='{"url": "https://evil.example/x"}')
    send(ui, "tool_policy", tool="open_in_browser", decision="committed", result="https://a.github.io/b/")
    assert ui.work["url"] == ""


def test_opening_a_project_shows_its_card_and_its_last_link(ui):
    """Dec 5: "open the dashboard project" read its files first, with no card until the open."""
    folder = ui._data_dir / "workspace" / "dash"
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<title>Dash</title>")
    (ui._data_dir / "published_sites.json").write_text(
        json.dumps({"dash": "https://quielq.github.io/me3-sites/dash/", "x": "https://evil.example/"}))
    send(ui, "tool_call_start", name="read_file", args={"path": "dash/index.html"})
    w = ui.work
    assert (w["folder"], w["title"], w["state"], w["url"]) == ("dash", "Dash", "ready", "https://quielq.github.io/me3-sites/dash/")


@pytest.mark.parametrize("name,args", [("open_published_site", {"site": "dash"}), ("open_served_page", {"name": "dash"})])
def test_opening_by_name_shows_the_card(ui, name, args):
    (ui._data_dir / "workspace" / "dash").mkdir(parents=True)
    send(ui, "tool_call_start", name=name, args=args)
    assert ui.work["folder"] == "dash"


def test_reading_a_document_or_a_missing_folder_is_not_a_project(ui):
    for path in ("me4/report.pdf", "nothere/index.html"):
        send(ui, "tool_call_start", name="read_file", args={"path": path})
    send(ui, "tool_call_start", name="open_published_site", args={"site": "nothere"})
    assert ui.work is None


def test_a_new_folder_starts_a_new_project(ui):
    _write(ui, "one/index.html")
    _write(ui, "two/sub/style.css")
    assert ui.work["folder"] == "two" and ui.work["files"] == ["sub/style.css"]


def test_a_path_out_of_the_workspace_is_not_a_project(ui):
    for path in ("../etc/passwd", ".versions/x.js", "loose.html"):
        send(ui, "tool_call_start", name="write_file", args={"path": path})
    assert ui.work is None


def test_the_page_has_the_new_cards_and_stays_self_contained():
    page = PAGE.read_text()
    for needed in ('id="ask"', 'id="work-card"', 'id="hint"', 'id="work-meta"', 'querySelector("span").textContent = where'):
        assert needed in page
    assert "innerHTML" not in page
    assert "filter:" not in page and "blur(" not in page


def test_an_undo_with_no_question_names_the_tool(ui):
    send(ui, "tool_policy", tool="cancel_timer", decision="undo_window_open", undo_s=5.0)
    assert ui.ask["text"] == "Cancel timer"
