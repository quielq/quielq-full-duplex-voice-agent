# Quick start details

The background behind `docs/quickstart-mac.md` and `docs/quickstart-pi.md`: what the switches do, one-time setup you rarely repeat, and what has been tested where. The quick starts themselves only list commands.

## What the switches do

| Switch | Effect | Without it |
| --- | --- | --- |
| `--stages stt=deepgram_flux,llm=anthropic,tts=cartesia` | Real hearing (Flux), brain (Haiku 5.5), and voice (Cartesia). Paid | Fakes, no spend |
| `--profile pi` | The Pi's audio devices, and WebRTC echo cancelling on (`configs/pi.yaml`, ADR-013) | The Mac profile |
| `--echo-cancel` | Echo cancelling on the Mac, for runs on the laptop speakers | A live run on the built-in speakers is refused |
| `--agent me4` | The ME4 research agent: the demo documents, the web, and page building (ADR-055 to ADR-057) | VIA, the generalist |
| `--ui` | The robot face at http://127.0.0.1:8770, with the Chat tab for typing | No face |
| `--spotify-player` | Spotify plays in the face page (Premium, ADR-031) | Music plays in the Spotify app, if at all |
| `ME3_WORKSPACE_LIVE=1` | `bash`, `serve`, and `open_in_browser` really run, sandboxed, each change after a spoken yes | Mocks: a task says done but makes nothing |
| `ME3_TOOL_STAGES=search=tavily` | Real web search | A fake search |
| `ME3_TOOL_STAGES=vision=anthropic` | Scanned pages and picture slides read by Haiku under the `anthropic_vision` cap | Those pages are not read |
| `ME3_TOOL_STAGES=delegate=anthropic` | Background tasks such as "make a deck" run on Haiku | A fake task reports done |
| `ME3_TOOL_STAGES=pages=github` | `publish_site` really publishes, after a spoken yes (ADR-049) | A mock |
| `ME3_TOOL_STAGES=comms=bridge` | Real messages and calls through the Mac bridge | Mocks |
| `music=spotify` in `--stages` | Real music | Simulated |

`ME3_TOOL_STAGES` on the command line replaces the one in `.env`, so name every live tool in it, comma separated. Every paid stage stops at its daily cap in `configs/providers.yaml`.

To route speech through our own MCP voice servers, use `--stages stt=voice_listen,llm=anthropic,tts=voice_speak`. It sounds the same, and the Deepgram and Cartesia keys stay inside the servers (ADR-032). `uv run python -m bench.voice_hop_probe` measures the hop for free.

## Keys (`.env`)

| Key | For | Needed |
| --- | --- | --- |
| `DEEPGRAM_API_KEY` | Hearing you (Flux) | Yes |
| `ANTHROPIC_API_KEY` | The brain (Haiku 5.5), vision, background tasks | Yes |
| `CARTESIA_API_KEY` | The voice | Yes |
| `TAVILY_API_KEY` | Web search | For real search |
| `OPENROUTER_API_KEY` | Other models in the picker | To use those |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Music | For real music |
| `ME3_PAGES_TOKEN`, `ME3_PAGES_REPO` | Publishing to GitHub Pages | To publish |
| `ME3_PHONE_BRIDGE_URL`, `ME3_PHONE_BRIDGE_TOKEN` | Messages through the Mac | For real messages |

Edit `.env` by hand. Never commit it or paste a key into a chat or a log.

## Mac: try saying (VIA)

| Say | What happens |
| --- | --- |
| "What time is it?" | The real time |
| "Set a timer for one minute" | It shows on the face and is said aloud when due |
| "Turn on the kitchen light" | The simulated light changes. You can also tap it |
| "What's the weather in Quezon City?" | Real weather |
| "Search for the latest news on Mars" | Real web search |
| "Build a small website about red pandas" | Writes files to `data/workspace`, then offers to open it |
| "Publish it", then "Open the published site" | Asks first, puts it on GitHub Pages, says the link, then opens it |
| "What does the handbook say about leave?" | Searches `data/documents` and names the document it used |
| "Delete the timer" | Waits 5 seconds. Say "cancel" to stop it |
| "Stop" while it talks | It goes quiet at once |

For the ME4 agent, the 38 demo questions in `bench/me4_cases/demo_questions.yaml` are a good list to try aloud (`docs/me4-checking-day.md`).

## What is real in a live run

| Tools | With the live command |
| --- | --- |
| Clock, notes, documents, weather, web pages, files | Real |
| Web search, music | Real, with your keys and switches |
| `bash`, `serve`, `open_in_browser`, `open_published_site` | Real and sandboxed with `ME3_WORKSPACE_LIVE=1`. Each asks for a spoken yes |
| `publish_site` | Mock unless `pages=github`. Asks for a spoken yes |
| Messages and calls | Mocks unless `comms=bridge`. Real iMessages went out through the bridge on Nov 6; calls not tried live yet |
| Lights, thermostat | Simulated, shown on the face |
| `send_file` | Always a mock |

## One-time setup

**Spotify** (needs Premium). Register `http://127.0.0.1:8888/callback` in your Spotify developer app, run `uv run python -m bench.spotify_login` once, and open the Spotify app before a run.

**Publishing to GitHub Pages.** Follow "Publishing a site to GitHub Pages" in `docs/tools.md`: a public repo with Pages on, and a token that reaches only that repo, in `.env`.

**Who VIA belongs to.** Edit `configs/owner.yaml`: the name, how it is said, and words for the speech recogniser. It is public, so put nothing private in it.

**Your documents.** Put files in `data/documents/<folder>`. The agent can read them but never change them. What each `data/` folder is for: `docs/data-layout.md`.

**Messages and calls through the Mac.** Follow "Messages and calls through the Mac bridge" in `docs/tools.md`, then add `comms=bridge` to `ME3_TOOL_STAGES`. Start the bridge in its own Terminal tab before the bot. Each message is read back and sent only after a spoken yes.

## Pi: first-time setup

You need a Raspberry Pi 5 with 64-bit Raspberry Pi OS (desktop), a USB mic, a USB speaker, the 7-inch display, and a network.

```bash
git clone https://github.com/quielq/quielq-full-duplex-voice-agent.git
```

```bash
cd quielq-full-duplex-voice-agent && scripts/pi_setup.sh
```

The script installs PortAudio, PipeWire ALSA, bubblewrap, uv, and Python 3.13, and creates `.env`; add the keys by hand. Then check it, with no cloud calls:

```bash
uv run pytest -q
```

```bash
uv run python -m bench.doctor --profile pi --offline
```

The `sandbox` section must say `bwrap`, and the `pi` section must show no throttling. Throttling means the power supply or cooling needs fixing first, because it stalls audio with no error.

For the ME4 documents the Pi also needs LibreOffice (`soffice --version`, already installed) to compute the workbooks' formulas (ADR-058), and `sudo apt install -y python3-openpyxl` so a page's own server can read a workbook (installed Dec 4).

**Audio devices.** `uv run python -m harness.audio_io` lists them. `configs/pi.yaml` uses the `pipewire` device for both. Change `audio.input_device` and `audio.output_device` only if it is missing. Point the speaker away from the mic. If another voice program holds the mic (VCM on our Pi), Quiel stops it before a run.

## Pi: the echo test (no cloud calls)

Make the speech clips on the Mac, since `say` is Mac only, then copy `data/echo_speech` to the same place on the Pi:

```bash
uv run python -m bench.echo_probe --make-speech data/echo_speech
```

On the Pi, stay quiet while this plays. It passes when no speech is detected on the cancelled audio after the first few seconds and both talkers are caught:

```bash
uv run python -m bench.echo_probe --profile pi --speech data/echo_speech --talker
```

The long one, about 5 minutes through the real transport, shows clock drift between the two USB devices. Set `audio.echo_delay_ms` in `configs/pi.yaml` to the best delay it reports. If it fails, the fallback is PipeWire echo-cancel (ADR-029).

```bash
uv run python -m bench.echo_probe --profile pi --speech data/echo_speech --transport --repeat 10
```

## Pi: real messages through the Mac

The Pi cannot send iMessages itself: `scripts/mac_phone_bridge.py` drives the Messages app, so it runs on the Mac and the Pi reaches it over the LAN.

1. On the Mac, with the bridge already working there, find its name with `scutil --get LocalHostName`.
2. In the Pi's `.env`, set `ME3_PHONE_BRIDGE_URL=http://<mac-name>.local:8765` and the same `ME3_PHONE_BRIDGE_TOKEN` as the Mac.
3. Copy the contacts from the Mac (git ignores the file): `scp data/contacts.yaml raspberrypi.local:quielq-full-duplex-voice-agent/data/`
4. `hostname -I` on the Pi gives its address. On the Mac, start the bridge with `--dry-run`, which sends nothing:

   ```bash
   uv run --env-file .env python scripts/mac_phone_bridge.py --host 0.0.0.0 --allow-from <pi ip> --dry-run
   ```

5. Check the link from the Pi. It prints `"status": "ok"` with `"dry_run": true`; a `403` says `address not allowed` (wrong `--allow-from`) or `bad token`. Then stop the dry-run bridge with Ctrl+C.

   ```bash
   uv run --env-file .env python -c "import os, urllib.request as u; print(u.urlopen(u.Request(os.environ['ME3_PHONE_BRIDGE_URL'], headers={'X-Bridge-Token': os.environ['ME3_PHONE_BRIDGE_TOKEN']}), timeout=5).read().decode())"
   ```

For each run, start the bridge on the Mac for real (without `--dry-run`), from the same app each time, since macOS asks once per app whether it may control Messages, and add `comms=bridge` to `ME3_TOOL_STAGES` on the Pi. The Mac must stay awake, on the same network, with Messages signed in. Restart the bridge if the Pi's address changes. A call opens a Call button on the Mac, and someone there must click it.

## Pi: start at boot

Not installed on our Pi yet. Turn on desktop autologin in `raspi-config`, then run `scripts/pi_setup.sh --service`. The service starts on fakes, so a reboot spends nothing. To go live, edit `~/.config/me3/bot.env` as its comments say, then `systemctl --user restart me3-bot`, and watch it with `journalctl --user -u me3-bot -f`. The service reads the repo's `.env`.

## Pi: the IPv6 problem

If Cartesia never speaks and the log shows `timed out during opening handshake`, the Wi-Fi is handing out an IPv6 address that does not reach Cartesia, and the WebSocket tries it first (seen Nov 6, `docs/class-benchmark.md`). `ip -6 addr show wlan0` shows a `scope global` line when it happens. Quiel turns IPv6 off until the next reboot with `sudo sysctl -w net.ipv6.conf.wlan0.disable_ipv6=1`.

## What has run on the Pi

- Nov 2 to 6: setup, tests, and live runs with Flux, Haiku 5.5, Cartesia, the face, and Spotify. On Nov 5 a live run through both voice servers, with the short echo probe, barge-in, and live `bash` in `bwrap` (run `20261105-203514-1a2f7a`). On Nov 6 the class benchmark, every course row under the class target (`docs/class-benchmark.md`).
- Dec 4: the ME4 demo files indexed in about 5 s with LibreOffice, the 38 demo questions typed (35 of 38, first audio p50 1.9 s), and a served page reading a workbook in `bwrap` (ADR-058).
- Not yet: the long echo drift test, the boot service, a message sent from the Pi through the bridge, and a live ME4 voice session.
