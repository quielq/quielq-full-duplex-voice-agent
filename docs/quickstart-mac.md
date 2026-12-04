# Quick start on the Mac

Run everything in the repo folder. Commands marked **paid** call cloud APIs, each under its daily cap. The rest spend nothing. What each switch does, the keys, what to say, and optional setup (Spotify, publishing, messages) are in `docs/quickstart-details.md`.

## First time only

```bash
uv sync
```

```bash
cp .env.example .env
```

Then add your keys to `.env` by hand (the list is in `docs/quickstart-details.md`).

## 1. Update

```bash
git pull
```

```bash
uv sync
```

## 2. Check

```bash
uv run python -m bench.doctor
```

## 3. Try it on fakes

```bash
uv run python -m harness.ui --demo
```

```bash
uv run python -m harness.bot --input text --say "turn on the kitchen light" --ui
```

The face is at http://127.0.0.1:8770.

## 4. Run VIA live (paid)

About $0.20 for 18 turns. Headphones work best; on the laptop speakers keep `--echo-cancel`.

```bash
ME3_WORKSPACE_LIVE=1 ME3_TOOL_STAGES=search=tavily,delegate=anthropic,pages=github uv run python -m harness.bot --stages stt=deepgram_flux,llm=anthropic,tts=cartesia,music=spotify --echo-cancel --ui
```

Open http://127.0.0.1:8770 and talk. Ctrl-C stops it. Leave out `music=spotify` or `pages=github` if you have not set them up.

## Or run the ME4 agent (paid)

Index the demo documents first:

```bash
uv run python -m servers.doc_index --zip data/me4_demo_source/me4.zip --name me4 --replace
```

```bash
ME3_WORKSPACE_LIVE=1 ME3_TOOL_STAGES=search=tavily,vision=anthropic uv run python -m harness.bot --agent me4 --stages stt=deepgram_flux,llm=anthropic,tts=cartesia --echo-cancel --ui
```

## 5. After a run

```bash
uv run python -m bench.run_report --live
```

```bash
uv run python -m bench.cost_ledger
```

## If something goes wrong

| Problem | Fix |
| --- | --- |
| "refused: output is MacBook Air Speakers" | Add `--echo-cancel`, or use headphones |
| It answers its own voice | Use headphones, or turn the volume down |
| The face says "Agent not running" | Start the live command with `--ui` |
| Port 8770 is busy | Stop the other run or demo |
| A task says done but nothing was made | `ME3_WORKSPACE_LIVE=1` is missing from the command |
| Wrong mic or speaker | `uv run python -m harness.audio_io`, then set the devices in `configs/mac.yaml` |
| It says it hit a limit | A daily cap: `uv run python -m bench.cost_ledger` |
| "Now playing" but no sound | Open the Spotify app first |
| Anything else | `uv run python -m bench.doctor`, then `uv run python -m bench.run_report --live` |
