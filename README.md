# ME3 and ME4: VIA, a full-duplex voice agent on a Raspberry Pi

VIA ("voice input agent", said "vee-yah") is a hands-free, English-only voice assistant built for AI222 at UP Diliman (MEng AI). You talk to it with no wake word and no button, you can cut it off mid-sentence, and it does real work through MCP tools.

ME3 is the voice agent itself. ME4 adds answering questions about a zip of documents, up to about 1 GB of PDFs, slides, Word files, spreadsheets, CSVs and scans, with a citation for every answer and the web when a question needs it.

It runs on a Raspberry Pi 5 with a USB mic, a USB speaker and a 7 inch touch screen, and on a MacBook with headphones for development.

## What it can do

| Ask it to | What happens |
|---|---|
| Build a website, then publish it | It researches with web search, writes the site into its workspace, checks it, puts it on GitHub Pages after a spoken yes, and opens the live link. The face shows the project, its files and the link |
| Look you up | It knows its owner from `configs/owner.yaml`, hears the name correctly, and searches for it |
| Answer from a zip of documents (ME4) | It indexes the zip in the background, answers while that runs, sums and counts tables with SQL, reads scanned pages with vision, and cites the document and its page, slide or sheet. Document agents answer only from their own folders |
| Run the house | Timers, alarms, notes, lights, thermostat, music, weather, web pages |
| Send a message | Reads it back, waits for "yes", then sends an iMessage through the Mac |
| Run a command | A sandboxed shell: reads run at once, changes ask first, and dangerous commands are refused |

Every action that changes something outside the workspace asks first. The question is built from the real arguments, never from the model's words, and only your voice can answer it. Most actions also wait 5 seconds so you can say "cancel".

## ME4: answering from a document zip

The `me4` agent answers spoken (or typed) questions about a zip handed over on the day, on the Pi. ADR-052 to ADR-055 hold the design and the results.

- **Two-pass ingest.** A fast pass parses every file with its page, slide or sheet into a local SQLite full-text index, cheapest files first, so questions can start within seconds. A second pass reads scanned pages and picture-only slides with Claude Haiku vision, under its own daily cap, and a page the agent asks for goes first. A 1 GB test corpus of 6,192 files ingests in 73 s on the Mac with a 150 MB memory peak.
- **Tables as read-only SQL.** Every CSV, sheet and document table is loaded into SQLite. The agent answers sums, counts and largest or smallest with one SELECT, under an authorizer that sees only its own tables and stops after 3 s. CSV sums went from 3 of 10 to 10 of 10.
- **A research agent.** Document search and reading, table queries, and web search and fetch, with no access to the workspace or the shell. Every answer names the document and the place, said naturally ("per the fleet register, trucks sheet").
- **A typed fallback.** If the room is noisy, the Chat tab on the face takes a typed question. It is the same turn as a spoken one, with the same questions before any action.

## What runs where

- **On the device:** the Pipecat 1.13 harness, Silero VAD, echo cancelling, audio in and out, the tool policy, the robot face, and every MCP server: the two voice servers (`voice-listen`, `voice-speak`) and ten task servers.
- **In the cloud:** speech to text (Deepgram Flux), the LLM (Claude Haiku 5.5), and text to speech (Cartesia). Each one has a hard daily spending cap.

When you cut VIA off, playback and the LLM stream stop, and the context keeps only the words you actually heard. `docs/codebase.md` follows one spoken turn through the code, with a diagram.

## How it performs

The class benchmark (fd-benchmark) on the Pi 5, Nov 6, 2026. Means, with p95 in brackets:

| Stage | Result | Class target |
|---|---|---|
| End of speech to reply audio | 1.46 s (1.96 s) | under 4.0 s |
| Speech recognition final | 0.43 s (1.18 s) | under 0.8 s |
| LLM first token | 0.53 s (0.70 s) | under 1.5 s |
| TTS first audio | 0.14 s (0.18 s) | under 0.6 s |
| Barge-in, speech to playback stopped | 0.70 s (two trials) | under 0.8 s |
| Word error rate | 5.5% | under 15% |

The method, the full results, and the comparison with GPT-4o Realtime, Gemini Live, Moshi and others are in `docs/class-benchmark.md`.

ME4 practice evaluation, Dec 2, 2026, on the Mac: 73 questions with gold answers over a fictional corpus and four public reports, scored by a tested grader (`bench/me4_eval.py`). Questions were typed, not spoken.

| Run | Right answers | Document and place cited | Cost for 73 questions |
|---|---|---|---|
| Baseline, before ME4 work (Nov 25) | 41 of 73 | almost none | $0.05 |
| Claude Haiku 5.5, `me4` agent, web search | 72 of 73 | 54 of 73 | $0.036 |
| Claude Sonnet 5.5, same agent | 73 of 73 | 58 of 73 | $1.86 |

Sonnet is not significantly better in a paired test and costs about 50 times more, so Haiku stays. Reply time p50 was 2.6 s. The citation score is partly limited by a strict grader. The method, the error bars, and the known gaps are in `docs/evals.md`. None of this has run on the Pi yet.

## Major enhancements

Each has an ADR in `docs/decisions/` with what was tried and measured.

| Enhancement | ADR |
|---|---|
| A tool policy that holds or asks before any action, with an undo window, and questions built from the real arguments | 011, 024 |
| Echo cancelling in the harness, so the Pi works with a separate speaker and no headphones | 013, 029 |
| Voice MCP servers that hold the speech provider keys, with audio on a local socket | 032 |
| A waiting phrase during slow tools, and spoken recovery when the network drops | 033, 037 |
| A sandboxed shell that asks in plain words before changes | 034 |
| Latency measured from audio samples, then tuned: eager end-of-turn and shorter replies | 036, 046 |
| A robot face with chat history, device taps, an agent picker and an agent builder | 027, 038, 039 |
| Building and publishing a website by voice | 049 |
| ME4 document ingest, tables as SQL, the retrieval bench, the research agent | 052 to 055 |
| An evaluation method with error bars and paired comparisons, and documentation practice mapped to public standards | `docs/evals.md`, `docs/documentation.md` |

## Try it with no spending

Every provider defaults to a free fake, so this needs no keys. You need Python 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

```bash
uv run pytest -q
```

```bash
uv run python -m harness.bot --input text --say "set a timer for one minute"
```

```bash
uv run python -m harness.ui --demo
```

The last command shows the robot face at http://127.0.0.1:8770, walking through a build, a publish question, the undo countdown, and the published link.

To try ME4 search on the fictional practice documents, still with no spending:

```bash
uv run python -m bench.me4_corpus
```

```bash
ME3_DATA_DIR=data/me4_eval uv run python -m servers.doc_index
```

```bash
ME3_DATA_DIR=data/me4_eval uv run python -m bench.retrieval_bench
```

These build the practice corpus, index it, and show how often search puts the right document and page near the top. On the fake LLM the agent only repeats the question; real answers need `--stages llm=anthropic` and a key (`docs/quickstart-mac.md`).

For a real zip, `uv run python -m servers.doc_index --zip docs.zip --name me4 --replace` unpacks it and runs the fast pass. The ME4 demo files and the 38 demo questions are described in `docs/me4-checking-day.md`, the data folders in `docs/data-layout.md`, and what the project cost in `docs/costs.md`.

## Run it live

Put your own keys in `.env` (start from `.env.example`), then follow `docs/quickstart-mac.md`. For the Pi, follow `docs/quickstart-pi.md`. The background for both is in `docs/quickstart-details.md`.

## Where to read next

| Start here | |
|---|---|
| `docs/quickstart-mac.md` | The commands to run it on a Mac, and what to do when something goes wrong |
| `docs/quickstart-pi.md` | The commands to run it on the Pi, including the ME4 agent |
| `docs/quickstart-details.md` | What each switch does, keys, what to say, one-time setup, and what has run where |
| `docs/live-demo.md` | Scripted demos, including build, publish and open |
| `docs/me4-checking-day.md` | The ME4 day on the Pi, step by step |

| How it works | |
|---|---|
| `docs/codebase.md` | Layout, how one spoken turn moves through the code, the key code |
| `docs/tools.md` | Every MCP tool, its guardrails, and how to add one |
| `docs/switches.md` | Every component that can be turned on or off, and its default |
| `docs/architecture.md` | The design review, with an "As built" summary at the top |
| `docs/decisions/` | Architecture decision records, ADR-001 onward. Each says what was decided, why, and what else was tried |

| Results and context | |
|---|---|
| `docs/class-benchmark.md` | Benchmark method and results |
| `docs/evals.md` | How the evaluations are run, the public standards they follow, and their gaps |
| `docs/documentation.md` | How the project is documented, and why |
| `docs/research.md` | The provider and licence research behind the design |
| `docs/privacy.md` | What is recorded, and what never leaves the device |
| `TODO.md` | Open work |
