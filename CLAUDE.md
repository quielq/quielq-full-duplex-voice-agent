# ME3 voice agent: rules for every session

ME3 is a hands-free, full-duplex, English-only voice agent for AI222 (UP Diliman MEng AI). Phase 1 runs on a MacBook Air with headphones; Phase 2 runs on a Raspberry Pi 5 with a separate USB mic and USB speaker and a 7-inch touch display. Only VAD, Smart Turn, and audio I/O run locally; ASR, TTS, and the LLM are cloud APIs.

`docs/architecture.md` is the source of truth for design. If an instruction and the review disagree, say so and follow the review unless Quiel says otherwise. Decisions that depart from it go in `docs/decisions/ADR-NNN-title.md` (context, decision, alternatives, consequences, source URL).

## Working rules

1. Plan first and wait for approval before writing code for a new step.
2. Never make a paid call or create a paid account without asking first. Every provider defaults to a fake; real providers are switched on one at a time in `configs/providers.yaml` after approval.
3. Keys come from `.env` only. Commit `.env.example`, never `.env`. Never print or log a key. Never commit audio recordings of people.
4. Verify, do not assume: check versions, flags, and APIs against current docs or the installed package. Record differences from the review in an ADR with the URL.
5. No em dashes or en dashes in documents, comments, or commit messages. Use commas, colons, or periods.
6. Small commits, one concern each, with clear messages.
7. Every provider call goes through `bench/cost_ledger.py` with a hard daily cap per provider. A cap of zero refuses the call.
8. The repo is public as a course requirement (Nov 3, 2026). Nothing private goes in it: keys, `.env`, recordings of people, `data/`, or `logs/`.
9. Report plainly. If a step fails, say what was tried and what happened. Do not retry the same failing command more than twice.

## Hard technical rules

- Never use TEN VAD (its licence bars competing with Agora). Silero VAD only.
- Pipecat 1.x APIs only. Never `allow_interruptions`, `interruption_strategies`, `MinWordsInterruptionStrategy`, or `TransportParams(vad_analyzer=...)`; stale arguments are silently ignored. Use `user_turn_strategies` and `LocalSmartTurnAnalyzerV3` for stop. See ADR-003 for the 1.13 replacements (`PipelineWorker`, `WorkerRunner`, `client.tools()` instead of `register_tools`, `settings=` objects).
- Keep `TextAggregationMode.SENTENCE` for TTS (token aggregation commits unspoken text on interruption).
- MCP carries control only. Audio flows on a local side channel. Voice tools: `listen`, `stop_listening`, `speak`, `stop`, `duck`, `unduck`, `interrupt`. Events (`speech_started`, `played_up_to` with word index and ms offset, ...) are MCP logging notifications on the `voice` logger, sent while `speak` or `listen` is open, because the sessionless MCP protocol drops unrelated notifications (ADR-008).
- `MCPClient` has no notification hook. `harness/voice_bridge.py` (`VoiceMCPBridge`) uses the raw MCP SDK `ClientSession` with a logging callback. Use `MCPClient` for ordinary tools.
- Pins move together: `pipecat-ai==1.13.0`, `fastmcp>=4.1,<5`, `mcp>=2,<3` (PR 5624 is merged). Test stdio and streamable HTTP. Do not add the `local-smart-turn` extra (ADR-001).
- Truncating context to what was heard needs TTS word timestamps: Cartesia, ElevenLabs WebSocket, Rime. Not Deepgram Aura-2 or Flux TTS. Cartesia is the live TTS (ADR-015, chosen by Quiel Nov 1, 2026). Aura-2 stays available but cannot truncate.
- Every MCP tool carries `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`. They are hints: the harness enforces policy. Destructive tools default to a mock with a roughly 5 s undo window. `harness/tool_policy.py` enforces this (ADR-011): a tool result of `waiting_for_undo` or `needs_confirmation` means it has not run, and only a transcript can release it. Anything open world and destructive needs a `readback` in `configs/tool_policy.yaml`, so the harness asks from the real arguments and the model does not (ADR-024).
- Tool names must be unique across all servers (Pipecat flattens them), so prefer `list_timers` over `list`.
- Headline latency comes from audio timestamps. Pipecat metrics frames are attribution only.
- Python 3.13 on both machines, managed by uv (ADR-002).
- Duck-then-decide is custom: scale output by about 0.3 on speech onset, decide within about 0.5 s using the allowlist (stop, wait, no, cancel, pause). Duck within 100 ms with Silero `start_secs` of about 0.064 to 0.1.
- Pipecat has no AEC. Phase 1 uses headphones. Phase 2 uses a separate USB mic and speaker with no hardware AEC, so `pi.yaml` turns on WebRTC AEC in the harness (ADR-013, ADR-029); PipeWire echo-cancel, then an RMS gate, are the fallbacks. `--echo-cancel` adds it on the Mac for speaker tests.
- `write_file` and `edit_file` have no undo window, because a multi-step job needs each file at once. The server keeps replaced versions in `data/workspace/.versions` (ADR-028). Do not extend this to any tool that leaves the workspace.
- The robot face (`--ui`, ADR-027, ADR-038) reads the event log and stays on 127.0.0.1. It draws the devices and the chat history. Its controls are the mic mute, the music buttons (`stop_music`, `resume_music`, `next_track`), a tap on a light (`set_light`, on or off only), and the thermostat steps (`set_thermostat`, half degrees from 16 to 30). Each goes through `ToolPolicy.run_from_screen`, which checks the arguments against `SCREEN_TOOLS` and refuses unless the policy would run the tool at once. Then the agent picker, with a model per session, and the builder. The question card, the project card, and the idle hint display only (ADR-051). The Chat tab's typed box (`/api/say`, ADR-055) enters the turn where a transcript does, so the policy still asks its questions and a typed yes answers them. Nothing on screen may skip a question the voice path would ask. With `--spotify-player` the page also plays Spotify (ADR-031, off by default), but it only plays.
- Agents (ADR-039): `configs/agents.yaml` has the generalist (VIA, shown as "VIA: Generalist"; bump `PROMPT_VERSION` in `harness/bot.py` when its prompt changes, ADR-047) and five document agents. A document agent starts only the docs server, scoped by `ME3_DOC_SCOPE` to its folders, and sees only the six read tools (`list_tables` and `query_table` run one read-only SELECT over its own tables, ADR-053). The scope is enforced in the server, never only in the prompt. The `me4` agent is the one research agent (ADR-055, ADR-056, ADR-057): the scoped docs server, the knowledge server, and the workspace server for building pages (file tools, `bash` and `serve` in the sandbox, open and publish, never `send_file`; the workspace server enforces the same scope). `open_served_page` opens a page only from a job `serve` started, by its name, on the port the server gave it, and only while that job is the one listening (ADR-057), with its own prompt (`RESEARCH_PROMPT_VERSION` in `harness/agents.py`). Custom agents from the builder live in `data/agents` and are document agents only: the builder cannot grant tools, change the policy, or raise a cap. An agent's model applies only on a live run: a fake LLM stage stays fake for every agent.
- The owner (ADR-050): `configs/owner.yaml` holds the owner's name, how it is said, likely mishearings, keyterms for Flux, and IPA for Cartesia. It is public, so nothing private goes in it. The prompt is built from it by `system_prompt` in `harness/bot.py`. `harness/pronounce.py` puts the real spelling back into the words Cartesia reports, so never register another text transform after the pronunciation one.
- OpenRouter (ADR-040): `llm=openrouter` uses only models listed and priced in `providers.yaml`. A model without a price is refused, so the cap never counts it as free. The picker, or `--model` on a scripted run, can put one session of any agent on another listed model.
- Every face change must stay cheap on the Pi: no filters or blur, animate only transform and opacity, redraw a section only when its data changes, no outside requests.

## Layout and commands

Running the agent: `docs/quickstart-mac.md` and `docs/quickstart-pi.md` (commands only); switches, one-time setup, and what has run where: `docs/quickstart-details.md`.

```
harness/        bot.py (entry point), agents.py, fakes, providers, MCP clients, tool policy, addressing, recovery, waiting phrase, context_window.py (last 20 turns, ADR-047), owner.py and pronounce.py (ADR-050), event log, cost observer, audio I/O, ui.py and ui_page.html (robot face), timer_watch.py, delegate_watch.py
servers/        voice_listen/, voice_speak/ (Flux and Cartesia relays, ADR-032, plus the stubs), voice_relay.py, tasks/clock, notes, thermostat, comms, lights, music (built, mocks except clock and notes; music has Spotify, ADR-022), knowledge, docs, workspace (built, ADR-021), delegate (built on fakes, ADR-035)
bench/          doctor.py, run_report.py, pi_logs.py, cost_ledger.py, latency_probe.py and latency_bench.py (ADR-036), interruption_test.py, voice_bridge_probe.py, voice_hop_probe.py, voice_fakes.py, task_runner.py, task_suite/cases/, fdb_adapter.py (class-benchmark entry for fd-benchmark, ADR-044, A/B switches ADR-045), fdb_judge.py (its judge inside the ledger)
configs/        mac.yaml, pi.yaml (profiles), providers.yaml (stage selection, caps, prices), tool_policy.yaml, agents.yaml, owner.yaml (who VIA belongs to, ADR-050)
docs/           architecture.md, codebase.md (layout, diagram, key code), switches.md (every on/off component), tools.md, research.md, privacy.md, live-demo.md, class-benchmark.md, decisions/
assets/         fallback_wavs/, sample_documents/ (fictional, copied into data/documents when missing)
```

```
uv sync                                                   # install
uv run pytest -q                                          # tests, all fakes, no spend
uv run python -m harness.bot --input text --mcp stdio     # scripted turn, no audio
uv run python -m harness.bot --input wav --wav x.wav      # wav through VAD and Smart Turn
uv run python -m harness.bot                              # live mic (headphones)
uv run python -m harness.audio_io                         # list audio devices by name, with rate support
uv run python -m harness.ui --demo [--data-dir d]         # robot face at http://127.0.0.1:8770, no bot, no spend
uv run python -m harness.agents [--seed]                  # list agents; copy missing sample documents
uv run python -m harness.bot --input text --agent customers --say "who manages Mayon Builders"   # one agent, scripted
uv run python -m bench.doctor [--quick] [--offline]       # health check, no spend; run this first when anything is wrong
uv run python -m bench.run_report [--live] [<run id>]     # timeline and anomalies for one run
uv run python -m bench.run_report --list 20               # one line per recent run
uv run python -m bench.pi_logs [--report]                 # copy the Pi's event logs to this Mac, so a run can be read with the Pi off (ADR-060)
uv run python -m bench.cost_ledger                        # today's spend per provider
uv run python -m bench.latency_probe <logs or run ids> [--last N]   # headline from audio marks, p50/p90/p95, warm-up dropped (ADR-036)
uv run python -m bench.latency_bench --sessions 3 --turns 8          # scripted wav turns on fakes, then the probe, no spend
uv run python -m bench.interruption_test --tts fake_words [--barge-in duck]   # step 4 and 5
uv run python -m bench.voice_bridge_probe                 # step 6, MCP hop cost
uv run python -m bench.voice_hop_probe [--frames 250]     # audio hop through the voice servers, loopback fakes, no spend (ADR-032)
uv run python -m bench.task_runner --repeat 5             # task suite on fakes, no spend
uv run python -m bench.eot_sweep --grid eot_threshold=0.7  # end-of-turn sweep on fakes, no spend (ADR-018)
ME3_LIVE=1 uv run pytest -q tests/test_live.py            # live Gate 1, spends about $0.0014
uv run python -m servers.doc_index --zip data/me4_demo_source/me4.zip --name me4 --replace   # the ME4 demo files: old folder to data/archive, unpack, recalculate workbooks, index, no spend (ADR-052, ADR-058)
uv run python -m bench.me4_corpus [--rows N --filler-mb M]   # ME4 practice corpus (fictional) and gold questions in data/me4_eval
uv run python -m bench.me4_eval [--kind csv_agg --limit N]   # ask and score them plus bench/me4_cases (real reports) with the me4 agent: answer, citation, time; fake LLM unless ME3_LIVE=1
uv run python -m bench.me4_eval --eval-dir data/me4_demo_eval --questions bench/me4_cases/demo_questions.yaml   # the 38 ME4 demo questions on their own copy (ADR-058)
ME3_DATA_DIR=data/me4_eval uv run python -m bench.retrieval_bench [--misses]   # right file and place at 1, 5, 10, 40 for the gold questions, no spend (ADR-054)
```

Live runs use this command (Haiku 5.5, ADR-025; Groq's rate limits stop long runs). Defaults stay fake.

```
uv run python -m harness.bot --stages stt=deepgram_flux,llm=anthropic,tts=cartesia,music=spotify --echo-cancel --ui
```

Add `ME3_WORKSPACE_LIVE=1 ME3_TOOL_STAGES=search=tavily,delegate=anthropic,pages=github` in front for multi-stage jobs such as building and publishing a website or a deck (`docs/tools.md`). Without them `bash`, `serve`, `open_in_browser` and background tasks are mocks, and a fake task still reports done.

 The bot starts all ten task servers; `--servers clock` narrows that. `bench.task_runner --stages llm=anthropic --all-servers` needs `ME3_LIVE=1`.

Spotify (demo only, ADR-022): register the redirect URI, run `uv run python -m bench.spotify_login` once, open the Spotify app, then add `music=spotify` to `--stages`. Audio plays in the Spotify app, not through the harness.

Live mic runs refuse the built-in speakers unless `--echo-cancel` is set (WebRTC AEC, ADR-013). `uv run python -m bench.echo_probe [--talker]` measures it with no cloud calls and reads aloud through the speakers.

The ME4 checking day, step by step: `docs/me4-checking-day.md` (ADR-055). The demo documents (Dec 4) are in `data/me4_demo_source`; what each `data/` folder is for: `docs/data-layout.md`; what the project cost: `docs/costs.md`.

Workbooks whose formulas have no saved values are recalculated by LibreOffice at ingest (ADR-058), so the Pi needs `soffice`. TODAY() is computed on the ingest day: index the demo files again on the morning. On the Pi the sandbox mounts each computed copy read-only over its original, so `serve` scripts read the values; the Mac cannot remap paths and reads the original. Tables drop their total rows; the text keeps them.

Document ingest (ADR-052): pypdfium2, python-docx, and python-pptx read every page, slide, and sheet with its location, three parse processes, cheapest first. Scanned pages and picture-only slides wait in the index's `vision` table; `ME3_TOOL_STAGES=vision=anthropic` reads them with Haiku 5.5 under the `anthropic_vision` cap, and a page the agent reads goes first.

General tools (ADR-021, ADR-024): weather and fetch are real by default, and `search` is a fake until `ME3_TOOL_STAGES=search=tavily`. File tools are real but confined to `data/workspace`, with `data/documents` read-only. `send_file` is always a mock.

`bash` and `serve` are mocks unless `ME3_WORKSPACE_LIVE=1`. Live, they pass `servers/command_policy.py` (ADR-034: reads run at once, changes and runs ask in plain words, `rm` keeps a copy) and run in `servers/sandbox.py` (`sandbox-exec` on the Mac, `bwrap` on the Pi). With no sandbox they refuse. Never weaken this.

`open_in_browser` is the only tool that leaves the sandbox: one HTML or PDF file from the workspace (or a project folder's `index.html`), after a spoken yes, and a mock unless `ME3_WORKSPACE_LIVE=1` (ADR-026, ADR-062). Do not widen it to other file types or to command text without a new ADR.

Exports (ADR-062): `export_pdf` prints a workspace page with headless Chromium and no network (a mock unless `ME3_WORKSPACE_LIVE=1`), and `export_table` also writes `.csv` and `.xlsx`. The tool policy writes to the bot's own context (`ToolPolicy.context`), never the provisional copy an eager turn carries.

Messages and calls are mocks unless `ME3_TOOL_STAGES=comms=bridge`, which needs `scripts/mac_phone_bridge.py` running on the Mac, the bridge settings in `.env`, and `data/contacts.yaml`. Calls need a click on the Mac. Real iMessages went out from the Mac on Nov 6. The bridge cannot run on the Pi (it drives the macOS Messages app); the Pi reaches it over the LAN (`docs/quickstart-details.md`, "Pi: real messages through the Mac"), which has not run yet.

`publish_site` sends one workspace folder to the one GitHub Pages repo in `ME3_PAGES_REPO`, and is a mock unless `ME3_TOOL_STAGES=pages=github` (ADR-049). The server makes the API calls itself, so `git`, `gh` and `curl` stay refused in `bash`. `open_published_site` opens only a site this device published, by name, and is a mock unless `ME3_WORKSPACE_LIVE=1`. Do not let either take an address or a repo from the model.

How tools work, how to add one, and which guardrails it needs: `docs/tools.md`. Read it before adding or changing a tool.

Addressing (`stay_silent`, ACTIVE/IDLE, level gate, mute) is built but off by default and has only run on fakes (ADR-016). Mute: `kill -USR1 <pid>` in mic mode.

Reply templates skip the second LLM call on simple tools, off by default (`--reply-templates`, ADR-020). `flux_forced` is built and off (ADR-019).

Not built yet (wait for approval): barge-in beyond the step 5 prototype (duck mode is off by default) and the model comparison. The class benchmark has run on the Mac and on the Pi (`docs/class-benchmark.md`); Pi runs are started by Quiel or in a Terminal tab Quiel can watch. `delegate` is built on fakes (ADR-035), and one live Haiku task ran from a script on Nov 4: a live worker needs `ME3_TOOL_STAGES=delegate=anthropic`.

Voice servers (ADR-032): `stt=voice_listen,tts=voice_speak` routes Flux and Cartesia through our MCP servers, which hold the keys. The provider messages ride a Unix socket per stream, and playback, ducking, and AEC stay in the harness. Run live on the Mac on Nov 4 (an 18 turn mic run through both servers, and the interruption bench through `voice-speak`); recovery and the hop cost are measured on fakes only, and nothing has run on the Pi.

Pi scripts are built and have not run on a Pi (ADR-030): the service stays on fakes until `~/.config/me3/bot.env` names live stages.

If Cartesia times out on the Pi (`timed out during opening handshake`), the Wi-Fi is handing out IPv6 that does not reach it. Quiel turns IPv6 off on `wlan0` until the next reboot (`docs/quickstart-pi.md`). Do not change Pi system settings yourself.

The waiting phrase is on (ADR-033): five clips rotate, after 1500 ms with no reply audio or when a slow tool starts, and the prompt tells the model not to say one itself. The clips are in `assets/fallback_wavs/` (Cartesia Skylar through voice-speak, Nov 4, $0.0029). Remake them with `ME3_LIVE=1 uv run python -m bench.make_phrases` if the voice changes.

Network loss (ADR-037): an STT, LLM, or TTS error starts a TCP probe of that provider's host (never an API call). If it fails, the stored `network_lost` clip plays once, other output is held, and the host is probed with backoff until `network_restored`. The spending-cap notice is the stored `cap_reached` clip. Both clips were made Nov 4; `ME3_LIVE=1 uv run python -m bench.make_phrases --recovery` remakes them if the voice changes.
