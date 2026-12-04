# Documentation: how this project is written down, and why that way

This page describes how the project keeps its documentation, which public practices it follows, and where each kind of document lives. It is for anyone joining the work, and for reviewers who want to see how decisions and results can be traced.

The method for evaluations has its own page, `docs/evals.md`.

## 1. The practices this follows

| Practice | What it asks for | Source |
|---|---|---|
| Architecture Decision Records (Nygard, 2011) | One short numbered file per significant decision: the context, the decision, and its consequences. Never rewrite an old one; supersede it with a new one. | https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions and https://martinfowler.com/bliki/ArchitectureDecisionRecord.html |
| Diátaxis (Procida) | Four kinds of documentation, each written differently: tutorials (learning), how-to guides (a task), reference (facts to look up), explanation (why). Mixing them is the usual reason docs are hard to use. | https://diataxis.fr |
| Docs as code | Docs live in the repo next to the code, change in the same commits, and get reviewed the same way. | Common practice; the ADR and Diátaxis sources above both assume it. |
| Model cards, datasheets, eval cards | Fixed sections for a model, a dataset, or an evaluation: purpose, data, method, metrics, results, limits. | Mitchell et al., 2019 (arXiv 1810.03993); Gebru et al., 2021; eval card proposals cited in `docs/evals.md` |
| Reproducible methods | Enough detail (versions, data, settings, run ids) for someone else to rerun a result. The Inspect Evals maintainers name incomplete method documentation as a main cause of results that cannot be reproduced. | https://arxiv.org/abs/2507.06893 |

## 2. Where each kind of document lives

The project's documents, sorted by Diátaxis kind. A new document goes in one kind; if it needs two, it becomes two documents.

| Kind | Purpose | Documents |
|---|---|---|
| Tutorial | Get a newcomer to a first working run | `docs/quickstart-mac.md`, `docs/quickstart-pi.md`, with `docs/quickstart-details.md` |
| How-to | Do one task | `docs/live-demo.md`, `docs/me4-checking-day.md`, the command list in `CLAUDE.md` |
| Reference | Look a fact up | `docs/switches.md` (every on/off switch), `docs/tools.md` (every tool and its guardrails), `docs/codebase.md` (layout), `configs/*.yaml` with their comments |
| Explanation | Why it is built this way | `docs/research.md`, `docs/architecture.md`, `docs/decisions/` (ADRs), `docs/evals.md`, `docs/privacy.md`, this page |
| Results | What was measured | `docs/class-benchmark.md`, the As built sections of ADRs, `docs/machine-exercise.md` and `docs/deck/` |

## 3. The decision process

Every change that affects design, cost, privacy, or a measurement goes through these steps.

1. **Research.** Check versions, APIs, and prices against current docs or the installed package, and save the source URL. A claim that could not be checked is marked unverified (`docs/research.md`, `docs/architecture.md`).
2. **Draft an ADR** in `docs/decisions/ADR-NNN-title.md` with these sections:
   - **Context:** the problem, with the numbers that show it (for example, ADR-053 starts from the 3 of 10 CSV sums);
   - **Decision:** what will be built, specific enough to review;
   - **Alternatives:** what else was considered and why it lost;
   - **Consequences:** costs, risks, and what changes for users;
   - **Verification plan:** how it will be tested and measured, including any success bar, written before the build;
   - **Sources:** URLs, with the date they were checked.
3. **Approval.** The owner approves the plan before any code. Any paid call is asked for separately and has a cap in `configs/providers.yaml` (`CLAUDE.md`, working rules 1, 2 and 7).
4. **Build** in small commits, one concern each, each message saying what changed and why.
5. **As built.** After the build, the ADR gets an "As built" section with the date, what differs from the plan, the measured results with their run ids and costs, and what has not been tested. The status line says plainly what is true: accepted, built on fakes, run live on the Mac, not yet run on the Pi.
6. **Update the reference docs** in the same branch: `CLAUDE.md` for rules and commands, `docs/switches.md` for switches, `docs/tools.md` for tools.
7. **Review and merge** through a pull request whose description lists what changed, the results, and what a reviewer should check.

An old ADR is not rewritten when a later one replaces part of it. The new ADR names the old one, and the old one's As built section points forward when that helps.

## 4. Writing rules

These keep the documents easy to check and to read aloud.

- Plain words and short sentences. One idea per bullet.
- No em dashes or en dashes; commas, colons, and periods instead (`CLAUDE.md`, working rule 5).
- Absolute dates ("Dec 2, 2026"), never "yesterday" or "last week".
- Every number with its unit, its n, and where it came from (a run id, a file, or a URL).
- Say what was not done or not verified, next to what was. "Built on fakes" and "measured live" are different claims.
- Nothing private in the repo: no keys, no `.env`, no recordings of people, nothing from `data/` or `logs/` (`docs/privacy.md`).

## 5. Gaps

- `docs/codebase.md` is dated Nov 25 and does not yet describe the ME4 ingest, tables, or the research agent.
- There is no changelog apart from the git history and the ADR list.
- Diagrams in `docs/diagrams/` are drawn by hand and can fall behind the code.

## 6. What this shows to an evaluations or voice AI team

Evaluation and research roles at AI labs and voice AI companies look for people who can turn a vague question into a measurement, run it carefully, and report it honestly. The evidence for each in this repo:

| What teams look for | Where it is shown here |
|---|---|
| Turning a product question into a metric with a clear definition | ADR-036 (the latency headline from audio samples), ADR-054 (a reranker adopt bar set before the trial) |
| Building a dataset that resists contamination, with gold sources | `bench/me4_corpus.py` (seeded, fictional facts), `bench/me4_cases/` (hand-checked pages of public reports) |
| Graders that are tested, and knowing when a grader is wrong | `bench/me4_eval.py` and its tests; the Dec 2 finding that 23 right citations were scored as misses (`docs/evals.md`, step 4) |
| Uncertainty: error bars, clustering, paired comparisons, intervals | `docs/evals.md` step 6; Wilson intervals in `docs/class-benchmark.md` |
| Error analysis that drives the next change, with before and after numbers | The ME4 chain from 41 to 69 of 73 (ADR-052, ADR-053, ADR-055) |
| Running a shared external benchmark and reporting it against published systems | `docs/class-benchmark.md` (Full-Duplex-Bench v1 and v1.5 through the course harness) |
| Cost awareness and guardrails on paid runs | `bench/cost_ledger.py`, the per-provider caps, the cost next to every result |
| Writing a decision so others can review it | 55 ADRs, each with alternatives, consequences, a verification plan, and sources |

Next steps that would close the gaps a lab reviewer is most likely to ask about are in `docs/evals.md`, section 5: repeated trials (pass^k), a human check of the grader, a power analysis, and a speech-in run of the ME4 questions.
