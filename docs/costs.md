# What the project cost (ME3 and ME4, Oct 21 to Dec 4, 2026)

Two kinds of spend:

1. **The agent's own provider calls** (speech to text, the LLM, text to speech, vision, web search). Every one goes through `bench/cost_ledger.py`, so the ledgers are a complete record. They price calls at list price, which is not always what was billed (free tiers and credits, below).
2. **Building it**: the Claude Code sessions that wrote the code, ran the tests and ran the evals. Claude Code ran on a **Claude Pro subscription**, so the real expense is the monthly Pro fee. The token figure in section 2 is only what the same work would have cost on the API, estimated from the session logs, and was never billed.

The prices used are the ones in `configs/providers.yaml` (each line names its source and date) and, for Claude Code, the Claude API list prices of Nov 2026.

## Summary

| | Amount (USD) | Basis |
|---|---:|---|
| Agent provider calls, list price | 17.08 | three ledgers, every paid call |
| Building it with Claude Code, real expense | Claude Pro fee, see section 3 | the subscription is what was paid |
| Building it with Claude Code, API-equivalent | about 424 | tokens in 69 sessions; not an expense, for scale only |
| Subscriptions and top-ups actually paid | see the table below | Quiel to confirm the amounts marked "to confirm" |

The agent itself is cheap to run: one live voice session on the Pi costs about $0.40 to $0.90, almost all of it speech (Cartesia and Deepgram). A scripted ME4 question costs about $0.001 on Haiku 5.5.

After the figures here were counted (Dec 4, evening), the ME4 demo-set runs added about $0.40: on the Mac two full runs and four reruns of one question (about $0.30 Haiku, $0.02 Tavily), and on the Pi one full run ($0.09).

## 1. Agent provider calls

### By ledger

| Ledger | List price (USD) |
|---|---:|
| Mac, `data/cost_ledger.jsonl` (live mic runs, benchmarks, demos, Gate 1) | 12.17 |
| Mac, `data/me4_eval/cost_ledger.jsonl` (ME4 vision pass and its web searches) | 1.65 |
| Pi, `data/cost_ledger.jsonl` on the Pi (Pi live runs, Nov 2 to 7) | 3.26 |
| **Total** | **17.08** |

About 2,600 runs on 15 days with a paid call, Oct 21 to Dec 4, 2026.

### By provider, with the units used

| Provider | Stage | Units | List price (USD) |
|---|---|---:|---:|
| Cartesia | text to speech (Sonic, Pro plan) | 137,917 characters | 6.90 |
| Deepgram | Flux speech to text | 393 minutes, 50 of them with keyterms | 3.61 |
| | Aura-2 text to speech | 17,267 characters | |
| Anthropic | Haiku 5.5, the live LLM | 14.7M input, 18.6M cache read, 3.2M cache write, 0.64M output tokens | 2.39 |
| OpenRouter | model comparison, the Sonnet 5.5 vs Haiku run ($1.86), benchmark judge | 1.27M input, 34K output tokens | 2.00 |
| Anthropic vision | Haiku 5.5 reading scanned pages (ADR-052) | 2.84M input, 2.42M output tokens | 1.49 |
| Tavily | web search | 62 searches | 0.50 |
| Groq | the first live LLM, before Haiku (ADR-025) | 1.53M input, 54K output tokens | 0.19 |
| Phone bridge, GitHub Pages, Spotify, Open-Meteo, UP DGX | free or notional | 7 messages and calls, 2 publishes, 283 requests, 44 forecasts | 0.00 |

Tokens across all LLM stages: about 38M input (most of it cache reads at a tenth of the price), 3.2M cache writes, and 3.1M output.

### By month

| Month | Speech (Cartesia, Deepgram) | LLM (Anthropic, OpenRouter, Groq) | Vision | Web search | Total |
|---|---:|---:|---:|---:|---:|
| Oct 2026 (Gate 1, first live runs) | 0.53 | 0.11 | 0 | 0 | 0.65 |
| Nov 2026 (ME3 build, Pi port, class benchmark) | 8.65 | 2.01 | 0 | 0.22 | 10.89 |
| Dec 1 to 4, 2026 (ME4) | 1.31 | 2.45 | 1.49 | 0.28 | 5.54 |

### What was billed, as against list price

- **Tavily:** the first 1,000 searches a month are free, so the 62 searches cost nothing.
- **Deepgram:** new accounts get free credit; the $3.61 came out of it. (To confirm: whether any card was charged.)
- **Groq:** free tier.
- **OpenRouter:** paid from the $20 top-up, plus OpenRouter's 5.5 percent purchase fee, which the ledger does not count.
- **Cartesia:** within the Pro plan's monthly characters, so the plan fee is the real cost, not the $6.90.
- **Anthropic:** paid from prepaid API credit.
- **Voyage** (rerank trial, ADR-054): never ran, the account had no payment method.

## 2. Building it with Claude Code

**This is not the actual expense.** Claude Code ran on a Claude Pro subscription, so what was paid is the Pro fee in section 3. The figures below are what the same tokens would cost at API prices, to show the scale of the work. They are separate from the agent's own API calls in section 1, which went through the project's API keys and the cost ledger; Claude Code never used those keys.

Counted from this project's Claude Code session logs only (`~/.claude/projects/*full-duplex*`: the repo folder, its six worktrees, and the first setup folder; 69 session files and 3 subagent files, Oct 21 to Dec 4, 2026), each response counted once. Other projects are not included.

By model:

| Model | Responses | Input | Cache read | Cache write | Output | API-equivalent (USD) |
|---|---:|---:|---:|---:|---:|---:|
| Claude Opus 5.5 | 4,940 | 11K | 954M | 18.0M | 4.00M | about 415 |
| Claude Fable 5.2 | 60 | under 1K | 12M | 0.3M | 0.07M | about 9 |
| Claude Haiku 5.5 | 8 | under 1K | about 0 | 0.1M | 0.01M | under 0.05 |
| **Total** | **5,008** | | **966M** | **18.4M** | **4.1M** | **about 424** |

By phase:

| Phase | Responses | Cache read | Cache write | Output | API-equivalent (USD) |
|---|---:|---:|---:|---:|---:|
| ME3 (Oct 21 to Nov 30) | 4,006 | 759M | 14.6M | 3.4M | about 341 |
| ME4 (Dec 1 to 4) | 1,002 | 207M | 3.7M | 0.7M | about 84 |

Nearly all of it was the main conversation; subagents used 8 responses and almost no tokens. About 85 percent of the dollar figure is cache reads.

Prices: Opus 5.5 $4 input, $20 output, $0.20 cache read; Fable 5.2 $8, $40, $0.20 per million tokens. Cache writes are counted at the one-hour rate (twice the input price), which Claude Code uses; at the five-minute rate the total would be about $360. Almost all of it is cache reads: each turn re-reads the conversation so far, which is why long sessions cost more than their output.

Against the Pro fee of $60 for three months, the API-equivalent figure is roughly seven times what was paid.

## 3. Subscriptions and top-ups

| Service | Plan or top-up | Used for | Amount |
|---|---|---|---|
| Claude (claude.ai) | Claude Pro, $20 a month (confirmed by Quiel), Oct to Dec 2026 | Claude Code: all development | $60 for three months |
| Cartesia | Pro, about $5 a month, 100K characters a month | text to speech (ADR-015) | to confirm months paid |
| OpenRouter | $20 credit, Nov 4, 2026 | model comparison, Sonnet run, judge | $20 plus fee |
| Anthropic API | prepaid credit, to confirm | Haiku 5.5 live LLM, vision | to confirm |
| Deepgram | free credit for new accounts | Flux, Aura-2 | $0 so far, to confirm |
| Groq | free tier | first live LLM | $0 |
| Tavily | free tier, 1,000 searches a month | web search | $0 |
| Spotify | Quiel's own account (Premium is needed for playback control) | music demo (ADR-022) | not a project cost |
| GitHub | free (public repo, Pages) | code, published sites | $0 |
| Voyage | no payment method added | rerank trial, paused | $0 |

## How to update this

```bash
uv run python -m bench.cost_ledger                    # today's spend per provider and the caps
scp raspberrypi.local:quielq-full-duplex-voice-agent/data/cost_ledger.jsonl /tmp/pi_cost_ledger.jsonl
```

Then add the Pi's ledger to the Mac's two and sum by provider and kind. The Claude Code figure comes from the `usage` field of each assistant message in the session logs, counted once per message id, priced at API list prices; it is a scale estimate, not a bill.
