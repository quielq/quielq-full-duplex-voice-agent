# Evaluations: the method, the standards behind it, and how ME3 and ME4 were measured

This page explains how this project measures its voice agent, and lines that method up with the public practice of AI labs, AI safety institutes, and standards bodies. Each step of the process says what good practice asks for, then what we did, with the file or ADR that holds it, then what is still missing.

How to run each eval is in `CLAUDE.md` (Layout and commands). Results live in the ADRs and in `docs/class-benchmark.md`. This page holds the method and the eval cards.

## 1. The standards this follows

No single standard for evaluations exists yet. These are the sources most cited by labs and evaluators as of December 2026, and what each asks of an eval.

| Source | What it asks for | Where it shows up here |
|---|---|---|
| NIST AI 800-2, *Practices for Automated Benchmark Evaluations of Language Models* (CAISI, initial public draft, comments closed March 31, 2026; not final as of Dec 2) | Three stages: define the evaluation objective and choose benchmarks; implement and run; analyse and report. Quantify uncertainty, do not overgeneralise, treat internet access during an eval as a contamination risk. | The process in section 2 follows its three stages. |
| Miller, *Adding Error Bars to Evals* (Anthropic, 2024) | Report the standard error with every score. Cluster it when questions come in related groups. Compare models with paired differences. Plan the number of questions with a power analysis. | `bench/me4_eval.py` reports clustered standard errors and `--compare` gives paired differences (section 2, step 6). |
| Anthropic, *Demystifying evals for AI agents* (January 2026) | An eval is a task, a trial, a transcript, and a grader. Grade the outcome, not the path. Measure reliability across repeated trials (pass@k against pass^k). | Every run keeps its transcript and tool calls. Repeated trials exist for the task suite (`--repeat`), not yet for ME4. |
| UK AISI, Inspect and the Inspect Evals best practices; AISI Engineering Playbook | Use standard components before custom ones, align the score with the outcome, write down exact-match rules, keep the method documented so others can reproduce it. | Scoring rules are written at the top of each bench file and in the eval cards below. |
| HELM (Liang et al., Stanford, 2022) | Standardise: many systems, the same scenarios, several metrics, and release the raw prompts and outputs. | Every eval reports accuracy, citation, time, and cost together. Raw answers are kept per run (not published, see section 4). |
| BetterBench (Reuel et al., NeurIPS 2024) | 46 quality criteria for a benchmark. Most benchmarks fail to report significance or to be replicable. | Section 4 checks our evals against its minimum list. |
| Model Cards (Mitchell et al., 2019) and Datasheets for Datasets (Gebru et al., 2021); eval card proposals (Eval Factsheets, EvalCards, Evaluation Cards, 2025 and 2026) | Document a model, a dataset, or an evaluation in a fixed set of sections: purpose, data, method, metrics, results, limits. The eval card formats are proposals, not an adopted standard. | Section 3 has an eval card per eval, using the sections the proposals share. |
| Full-Duplex-Bench v1, v1.5, v2, v3 (Lin et al., 2025 and 2026) | For full-duplex voice: takeover rate on pauses, turn-taking, interruption, and backchannels; latencies from the audio; v3 adds tool use under real disfluent speech. | The class benchmark adapts v1 and v1.5 (`docs/class-benchmark.md`, ADR-044, ADR-045). |
| ITU-T G.114 (2003, in force) | One-way delay in a conversation: keep it under 400 ms for network planning; older editions said most uses are not affected below 150 ms. | Our latency is turn latency, not one-way delay, so G.114 is context, not a target (section 2, step 1). |
| ITU-T P.800 and P.808 | Speech quality as a mean opinion score from listeners, in a lab (P.800) or crowdsourced (P.808, 2021). | Not done. TTS quality is taken from the provider. Listed as a gap. |

## 2. The process, step by step

The steps follow NIST AI 800-2's three stages. In practice the loop goes round many times: error analysis sends you back to the data or the system.

### Stage A: define the objective and choose the benchmarks

**Step 1. Say what is measured, and which decision it informs.**

- *Good practice:* name the construct (what the number stands for), the decision the number will drive, and the target before running anything.
- *What we did:*
  - Every eval starts as the Context section of an ADR, which names the decision. For example, ADR-054 asks whether a reranker earns its latency on the voice path.
  - The latency headline is defined once, in ADR-036: from the last voiced input sample to the first voiced reply sample at the device, read from the audio itself, with Pipecat's metrics frames used only to attribute where the time went. The course's targets (under 4 s end to end, under 0.8 s barge-in) are written next to each result.
  - ME4's objective: answer questions about an unseen document zip correctly, with a reference to the file and page, quickly, on the Pi.
- *Gap:* no measure of answer usefulness beyond right or wrong.

**Step 2. Build or choose the data, and write down where it comes from.**

- *Good practice:* record provenance and licence, check for contamination (the model may have seen the answers), cover the kinds of cases that matter, and keep gold answers with their exact source.
- *What we did:*
  - **ME4 practice corpus** (`bench/me4_corpus.py`): a fictional freight cooperative, generated from a fixed seed. The facts are random, so no model can know them in advance, and the same seed always gives the same files and answers. Each question has a kind (csv_agg, scanned, multi_doc, unanswerable, web, and so on), a gold answer, and gold references down to the page, slide, or sheet. Unanswerable questions check that the agent says so instead of guessing.
  - **Public reports** (`bench/me4_cases/public_questions.yaml`): 22 questions hand-checked against four real reports (World Bank, ADB, JICA, a 1905 scan), with the page each answer was read from and the licence in `bench/me4_cases/README.md`. These can be contaminated (the models may have read the reports), which is why the fictional set exists.
  - **Class benchmark**: the course's fd-benchmark clips, which come from Full-Duplex-Bench, used unchanged (`docs/class-benchmark.md`).
  - **Task suite** (`bench/task_suite/cases/`): scripted voice requests with expected tool calls.
- *Gap:* the gold answers were written by the same team that built the agent, so there is no independent check of the gold. The set has 73 questions, which is small (step 6 shows what that means for the error bars).

**Step 3. Decide the success criteria before the run.**

- *Good practice:* pre-register the bar, so the result cannot move the goal.
- *What we did:*
  - ADR-054 set the reranker's adopt bar before any paid call: the right place in the top 5 rises from 51 to at least 56 of 70, the top hit rises by at least 8, and the added time stays under 300 ms at p50.
  - Every ADR since ADR-036 ends with a Verification plan written before the build, and an As built section written after it with the measured numbers.
  - The class benchmark's targets came from the course, before our runs.
- *Gap:* the ME4 eval has no fixed pass mark of its own.

### Stage B: implement and run

**Step 4. Choose the grader, and make it as simple as the outcome allows.**

- *Good practice:* prefer exact rules over a model judge. If a judge is needed, use a known one and check it against people. Grade the outcome, not the path.
- *What we did:*
  - `bench/me4_eval.py` grades with written rules, no judge:
    - **answer:** a number in the reply within the question's tolerance (counts must match exactly), or the gold's key words, or a plain "not in the documents" for unanswerable questions;
    - **cited:** the gold file named by its title words, plus its page or slide;
    - **retrieved:** the gold file reached any tool call, which separates a search miss from a reading miss.
    - **web_ok** (Dec 3, ADR-056): the agent picked the right source. A `web` question must call `search` or `fetch_content`; an `unanswerable` or `org_not_web` question must call neither. Other kinds are not counted.
    - **build** (Dec 3, ADR-056): the one `build` question is scored on the page, not the reply: the newest `index.html` in the workspace must hold all 120 truck ids, sorting and filtering script, and no outside script or style.
  - **Changing a grader after seeing results is a known way to fool yourself.** The rule here: change only how a right answer may be written (never what counts as right), apply the change to every run, and read every verdict it flips. On Dec 2 the Sonnet run showed three such format gaps; the fix flipped six Sonnet verdicts to right and none of Haiku's, and all six were read and are right.
  - The rules read numbers and page numbers written as words, since the agent is told to speak them ("page seven", "fourteen million"). Before that fix, 23 correct citations were scored as misses (Dec 2). A grader bug like this is the most common way an eval lies, so each rule has unit tests in `tests/test_me4_eval.py`.
  - The class benchmark uses the papers' own judge (GPT-4o) for the interruption relevance score, inside our cost ledger (`bench/fdb_judge.py`).
- *Gap:* no human check of the rule grader on a sample of replies.

**Step 5. Run it so someone else could run it again.**

- *Good practice:* pin versions, seeds, and settings; keep raw outputs; record the run; drop warm-up; keep cost visible.
- *What we did:*
  - Versions are pinned (`pyproject.toml`, ADR-001, ADR-003). Every prompt has a version in the event log (`PROMPT_VERSION` in `harness/bot.py`, `RESEARCH_PROMPT_VERSION` in `harness/agents.py`, ADR-047).
  - Every run has an id. The event log and each answers file (`data/me4_eval/runs/<time>-<llm>.jsonl`) keep the question, the reply, every tool call and result, the time marks, and the cost, so a run can be scored again with `--score` without asking again.
  - Every paid call goes through `bench/cost_ledger.py` with a daily cap per provider, so each result has a price.
  - The latency probe drops the first three turns of each session as warm-up (ADR-036).
  - Defaults are fakes, so the plumbing of every eval runs free in the tests before any paid run.
- *Gap:* LLM sampling is not seeded, and each ME4 question is asked once per run.

### Stage C: analyse and report

**Step 6. Put error bars on every number.**

- *Good practice:* report the standard error (SE) with each mean; cluster it when questions are related; compare systems by paired differences; give confidence intervals for rates; give percentiles for latency, never only the mean.
- *What we did:*
  - `bench/me4_eval.py` reports `answer_se`, and `answer_se_clustered` and `cited_se_clustered` with questions clustered by kind. Questions of one kind come from one template and tend to pass or fail together, so the clustered SE is the honest one.
    - Dec 2, me4 agent: answers 94.5% with SE 2.7 points; citations 83.6% with clustered SE 8.3 points.
    - A 95% interval is about two SEs each way, so the citation rate is somewhere around 67% to 100%. That is why one rerun of 73 questions cannot separate two prompts that differ by a few points.
  - `--compare A B` gives the paired difference of two runs on the same questions, with a clustered SE and a 95% interval, plus how many questions each side won and the paired change in reply time.
  - The class benchmark reports rates with 95% Wilson intervals, for example 5 of 5 meaning anything from 56% to 100%.
  - Latency is reported as p50, p90, and p95 with n (ADR-036).
- *Gap:* no power analysis yet for how many questions ME4 needs to detect a given difference.

**Step 7. Read the misses, sort them by cause, fix, and rerun what the fix touches.**

- *Good practice:* error analysis is where an eval pays off. Sort failures by cause (data, retrieval, reasoning, grader), fix the cause, rerun, and keep the old run for comparison.
- *What we did:* the ME4 history is a chain of this loop.

| Date | Run | Right answers | Cited | Cause of the main misses, and the fix |
|---|---|---|---|---|
| Nov 25 | baseline, document agent | 41 / 73 | 0 | pptx unread, docx tables lost, scans empty, no page numbers in the index: ADR-052 two-pass ingest |
| Dec 2 | after ADR-052 | 47, then about 57 after a path fix | 36 | CSV sums by reading pages: ADR-053 tables as SQL |
| Dec 2 | me4 agent (ADR-053, 055) | 69 / 73 (SE 2.7) | 61 / 73 (clustered SE 8.3) | web questions on a fake search; narration between tool calls; a page not read: prompt r2, the narration filter, Tavily |
| Dec 2 | me4 agent, r2, Tavily | 72 / 73 | 54 / 73 | paired against the row above: answers +4.1 points (not significant), citations -9.6 points (significant), first audio +459 ms from the narration filter, which was then turned off |
| Dec 2 | Sonnet 5.5, same setup | 73 / 73 | 58 / 73 | paired against Haiku r2: no significant difference, 1.1 s slower, 52 times the cost; Haiku stays |
| Dec 3 | me4 agent, r3 (ADR-056), Tavily | 75 / 77 | 61 / 77 | paired against r2 with Tavily on the same 73: answers -1.4 points, citations +5.5 points, neither significant. The built page has all 120 trucks; the grader first missed it because it read only index.html. One search with the agent's own words filled every slot with one 1905 report: one hit per page in local_search (ADR-054) |
| Dec 3 | me4 agent, r4 (ADR-057), Tavily | 76 / 78 | 63 / 78 | paired against r3 on the same 77: answers the same, citations +1.3 points (not significant). The new server page question was built as asked; the grader first wanted $PORT in the command, and the server guessed the documents' path: $DOCUMENTS for commands, and cd as a read |

  - The `retrieved` score splits each miss into "never found the file" and "found it but answered wrong". On Dec 2, 72 of 73 runs reached the right file, so the remaining work is reading and answering, not search.
  - `bench/retrieval_bench.py` checks retrieval alone, at no cost, so a change to ingest or search can be checked without a paid run (ADR-054).
- *Gap:* misses are sorted by hand, one run at a time.

**Step 8. Report with the limits next to the numbers.**

- *Good practice:* say what the number does and does not mean; give n, the interval, the cost, the date, and the versions; keep claims inside what was tested.
- *What we did:*
  - Each ADR's As built section gives the date, the run id, n, the cost, and what was not tested. For example: "Built on fakes; not yet run live or on the Pi."
  - `docs/class-benchmark.md` separates the class benchmark's clock from our own latency headline and says the two are not like for like.
  - Section 3 below has an eval card for each eval.

**Step 9. Keep it running.**

- *Good practice:* an eval is a regression check. Version it, run it after changes, and retire it when it stops telling you anything.
- *What we did:*
  - About 880 tests run on fakes for free with `uv run pytest -q`.
  - The retrieval bench and the task suite run with no spend after any change.
  - The eval files are in git with the code they measure. Prompt versions and stage settings are in every run's log.
- *Gap:* no scheduled run; evals run when someone asks.

## 3. Eval cards

Each card uses the sections the eval card proposals share.

### ME4 document questions (`bench/me4_eval.py`)

- **Purpose:** whether the ME4 agent answers questions about a document zip correctly, cites the file and page, and how fast, before the checking day.
- **Data:**
  - 56 generated questions over a fictional corpus (seeded, contamination-free), 21 kinds, including unanswerable and web questions, and since Dec 3 two that ask for the web when the documents hold the answer (`org_not_web`), one public fact about a truck model the documents name (`named_public`), one page to build (`build`), and one page that needs a server (`serve_build`, ADR-057);
  - 22 hand-checked questions over four public reports.
  - Gold: answer, tolerance, file, and page, slide, or sheet.
- **Method:** each question in its own scripted text session through the real pipeline (tool policy, ledger, filters), with the `me4` agent by default. Live runs need `ME3_LIVE=1`.
- **Metrics:**
  - answer, cited, and retrieved, each with clustered SE by kind;
  - first audio and full reply time, p50 and p90;
  - cost.
- **Results:** see the table in step 7, and the As built sections of ADR-052, ADR-053, and ADR-055.
- **Limits:**
  - 73 questions;
  - one trial per question;
  - gold written in house;
  - text input, so no speech recognition errors;
  - Mac only so far.

### ME4 demo questions (`bench/me4_cases/demo_questions.yaml`, ADR-058)

- **Purpose:** whether the agent answers what a checker might ask about the real demo documents, before the day.
- **Data:** 38 questions over the six demo files, in ten kinds (inventory, branches, org chart, curriculum, logic, two documents, documents plus web, a static page, a served page, unanswerable). Gold answers computed with SQL over the recalculated workbooks or read from the PDF and docx text. The expiry questions are left out, since TODAY() moves them.
- **Method:** `bench.me4_eval --eval-dir data/me4_demo_eval --questions bench/me4_cases/demo_questions.yaml`, the same pipeline and grader as above, on a separate copy of the files. A build question may give its own `row_id` pattern.
- **Results:** in ADR-058.
- **Limits:** 38 questions, one trial each, gold written in house by the same person who fixed the misses, so it is a checklist more than a held-out test.

### Retrieval bench (`bench/retrieval_bench.py`)

- **Purpose:** whether search puts the right file and page in front of the agent, without paying for an LLM.
- **Data:** the ME4 questions that have a gold file (70).
- **Method:** the same BM25 query `local_search` runs, top 40 chunks, ranks of the first right file and of the first right file and page.
- **Metrics:** file and place at 1, 5, 10, and 40; p50 and p90 query time.
- **Results:**
  - Dec 2, before vision finished on the rebuilt index: place at 5, 43 of 70; at 40, 55 of 70; 3.4 ms p50.
  - The baseline after vision is in ADR-054.
- **Limits:** measures ranking only, not whether the agent reads the hit well.

### Latency headline (`bench/latency_probe.py`, `bench/latency_bench.py`, ADR-036)

- **Purpose:** the time a person waits, measured where they hear it.
- **Method:**
  - sample-level audio marks at the input and the output;
  - the waiting clip excluded;
  - three warm-up turns dropped per session;
  - tool and no-tool turns reported apart.
- **Metrics:** p50, p90, p95, n, mean, and cost per turn.
- **Limits:** the device latency is PortAudio's estimate, and the input threshold assumes a quiet room.

### Class benchmark (fd-benchmark, `docs/class-benchmark.md`)

- **Purpose:** turn-taking quality against published full-duplex systems, on the course's shared method.
- **Data:** Full-Duplex-Bench v1 and v1.5 clips through the course harness, unchanged.
- **Metrics:**
  - takeover rates with Wilson intervals;
  - latencies from the recording;
  - the judge score;
  - the course stage latencies and WER.
- **Results:** Mac and Pi runs, Nov 6. All course targets met on the Pi.
- **Limits:** five rounds at most, so wide intervals; one judge model.

### Task suite (`bench/task_runner.py`)

- **Purpose:** whether voice requests reach the right tool with the right arguments, repeatably.
- **Method:** scripted cases, repeated with `--repeat`, on fakes or a live LLM.
- **Limits:** expected calls are written by hand; covers the tools that existed when each case was added.

## 4. Checked against BetterBench's minimum list

| Criterion | ME4 eval | Note |
|---|---|---|
| Purpose and scope stated | yes | ADR-052 to ADR-055, this page |
| Data provenance and licence | yes | generator and seed; public reports' sources in `bench/me4_cases/README.md` |
| Contamination considered | yes | fictional corpus for that reason |
| Scoring documented and tested | yes | rules in the file header, unit tests |
| Statistical significance reported | yes, since Dec 2 | clustered SE, paired differences |
| Code available | yes | public repo |
| Raw outputs available | partly | kept locally in `data/`, which the repo keeps out because runs can hold private text |
| Replicable by others | partly | the corpus regenerates from the seed; the public reports must be downloaded by hand |
| Human baseline | no | gap |

## 5. Known gaps, in order of what they would change

1. **The citation grader is too strict in three known ways** (found Dec 2, deliberately not fixed after seeing the results that showed them):
   - it wants every word of the file name, so "the signed lease memo" fails on "scan" and "Asian Development Bank" fails on "adb";
   - the gold names one page when a fact appears on several;
   - a scanned report's printed page number differs from the PDF page index the gold uses.
   The fix belongs before the next comparison, with a hand-checked sample to confirm it.
2. **One trial per question.** Repeating each question three to five times would give pass^k (does it answer right every time), which matters more for a demo than one lucky pass.
3. **No independent check of the gold or the grader.** A second person scoring 20 replies by hand would show how often the rules disagree with a person.
4. **Small n.** 73 questions give about plus or minus 5 points on accuracy at best. A power analysis should set the size before the next comparison.
5. **Text in, not speech in.** ME4 runs skip speech recognition. A wav run of the same questions through Flux would add its errors.
6. **No listener ratings.** Speech quality has no P.800 or P.808 style score.

## Sources

- NIST AI 800-2 initial public draft: https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.800-2.ipd.pdf, and the CAISI guidelines page: https://www.nist.gov/caisi/guidelines
- Miller, Adding Error Bars to Evals (arXiv 2411.00640): https://arxiv.org/abs/2411.00640, and Anthropic's summary: https://www.anthropic.com/research/statistical-approach-to-model-evals
- Anthropic, Demystifying evals for AI agents: https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents
- UK AISI Inspect: https://inspect.aisi.org.uk, Inspect Evals best practices: https://ukgovernmentbeis.github.io/inspect_evals/contributing/repo/BEST_PRACTICES.html, AISI Engineering Playbook: https://www.aisi.gov.uk/blog/releasing-aisis-engineering-playbook
- HELM (arXiv 2211.09110): https://arxiv.org/abs/2211.09110
- BetterBench (arXiv 2411.12990): https://arxiv.org/abs/2411.12990 and https://betterbench.stanford.edu
- Model Cards for Model Reporting (arXiv 1810.03993): https://arxiv.org/abs/1810.03993; Datasheets for Datasets (Gebru et al., 2021)
- Eval Factsheets (arXiv 2512.04062): https://arxiv.org/abs/2512.04062; EvalCards (arXiv 2511.21695): https://arxiv.org/abs/2511.21695; Evaluation Cards (arXiv 2606.09809): https://arxiv.org/abs/2606.09809
- Full-Duplex-Bench v1 (arXiv 2503.04721): https://arxiv.org/abs/2503.04721; v2 (arXiv 2510.07838): https://arxiv.org/abs/2510.07838; v3 (arXiv 2604.04847): https://arxiv.org/abs/2604.04847
- ITU-T G.114: https://www.itu.int/rec/T-REC-G.114; ITU-T P.808: https://www.itu.int/rec/T-REC-P.808
