# Quick start on the Pi

Run everything on the Pi, in the repo:

```bash
ssh raspberrypi.local
```

```bash
cd ~/quielq-full-duplex-voice-agent
```

Commands marked **paid** call cloud APIs, each under its daily cap. The rest spend nothing. What each switch does, first-time setup, and the echo and messaging setup are in `docs/quickstart-details.md`.

## 1. Update

```bash
git pull
```

```bash
uv sync
```

## 2. Check

```bash
uv run python -m bench.doctor --profile pi --quick
```

```bash
ip -6 addr show wlan0
```

If that shows a `scope global` line, Cartesia may not connect. Turn IPv6 off until the next reboot:

```bash
sudo sysctl -w net.ipv6.conf.wlan0.disable_ipv6=1
```

## 3. Index the ME4 documents

Again on the demo morning, so the dates the workbooks compute match the day.

```bash
uv run python -m servers.doc_index --zip data/me4_demo_source/me4.zip --name me4 --replace
```

## 4. Run the ME4 agent (paid)

About $0.40 a session.

```bash
ME3_WORKSPACE_LIVE=1 ME3_TOOL_STAGES=search=tavily,vision=anthropic,pages=github uv run python -m harness.bot --profile pi --agent me4 --stages stt=deepgram_flux,llm=anthropic,tts=cartesia --ui
```

Talk, or type in the Chat tab on the face. Ctrl-C stops it. `pages=github` lets it publish to GitHub Pages after a spoken yes; drop it to keep publishing a mock. The startup log lists every tool that is still a mock.

## Or run VIA, the everyday assistant (paid)

```bash
ME3_WORKSPACE_LIVE=1 ME3_TOOL_STAGES=search=tavily,delegate=anthropic uv run python -m harness.bot --profile pi --stages stt=deepgram_flux,llm=anthropic,tts=cartesia --ui
```

## 5. After a run

```bash
uv run python -m bench.run_report --live
```

On the Mac, copy the Pi's run logs over, so the run can be read once the Pi is off:

```bash
uv run python -m bench.pi_logs --report
```

```bash
uv run python -m bench.cost_ledger
```

## Test the 38 demo questions, typed (paid)

About $0.10. It uses its own copy of the files, so the demo's index and workspace stay as they are.

```bash
ME3_DATA_DIR=$PWD/data/me4_demo_eval uv run python -m servers.doc_index --zip data/me4_demo_source/me4.zip --name me4 --replace
```

```bash
ME3_LIVE=1 ME3_TOOL_STAGES=search=tavily uv run python -m bench.me4_eval --eval-dir data/me4_demo_eval --questions bench/me4_cases/demo_questions.yaml --stages llm=anthropic
```

## If something goes wrong

| Problem | Fix |
| --- | --- |
| Cartesia never speaks, log says `timed out during opening handshake` | The IPv6 command in step 2 |
| No sound in, or the mic is busy | VCM holds the mic: stop it first. `uv run python -m harness.audio_io` lists devices |
| A dashboard figure is said to be missing | `soffice --version`, then step 3 again |
| It says it hit a limit | A daily cap: `uv run python -m bench.cost_ledger` |
| A task says done but nothing was made | `ME3_WORKSPACE_LIVE=1` is missing from the command |
| Anything else | `uv run python -m bench.doctor --profile pi`, then `uv run python -m bench.run_report --live` |
