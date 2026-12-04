# ADR-059: Fixes from the first live ME4 voice run on the Pi

Status: accepted. Quiel approved all seven fixes on Dec 4, 2026 ("Yes, all seven"). Built and tested on fakes. Not yet run live.

## Context

Run `20261204-224540-f9e795` was the first live voice session with the `me4` agent on the Pi: 39 turns, 22 minutes, $0.79, prompt r7. Quiel had to correct it again and again. From the event log:

- **A mock was reported as a success.** `pages=github` was off, so `publish_site` returned `"mock": true, "published": false`. The harness has no idea of a mock, so it sent the model `RESULT_NOTE` ("has now run and succeeded"), and the agent said the dashboard was on GitHub Pages. Nothing was published, and there was no link to give.
- **A failure after a yes never reached the model.** `open_published_site` then failed ("no site named seven-eleven-dashboard has been published"). After `commit_failed` the harness played only "Sorry, that did not go through" and did not start a reply. Asked why, the model guessed it was still waiting for a yes, and asked for one twice more.
- **Ties hidden by LIMIT.** "The best seller" ran `ORDER BY units_sold_30d DESC LIMIT 1` and named one product of two at 173 units. Asked if it was the only one, it said yes before running the check that showed the tie.
- **Mishearing.** Flux wrote "this might be more" and "this might be marked" for Mighty Mart, and the model answered for 7-Eleven. Keyterms came only from `configs/owner.yaml`.
- **A prerequisite chain cut short.** For "if a student fails AI 202", it read search snippets, listed the wrong third-year first-semester courses, and named only AI 303. The curriculum gives AI 301, AI 302 and AI 303: AI 301 and AI 302 need AI 203, which needs AI 202.
- **Builds that stall.** The agent works only while it replies, and a new question ends the reply. On turn 6 it gathered the rows, said "I'll build the dashboard now", and stopped after about 30 s of output with no tool call. Turn 24 went silent for about 100 s the same way. A reply that stops at `max_tokens` loses its unfinished tool call, and typing 88 branch rows into `data.js` is that long. The log did not record why a reply stopped, so this cause is likely, not proven. Later turns answered "how is the dashboard going" with promises, and with older turns trimmed out of context it wrote figures "from memory".
- **An ambiguous question.** "Where is the parent company of 7-Eleven headquartered?" was answered for the Philippine operator (Philippine Seven, whose parent is President Chain Store in Taipei), not for the brand.

## Decision

1. **Mock and failed results reach the model as what they are** (`harness/tool_policy.py`). A held tool's result with `"mock": true` is logged `committed_mock`, its tool message says `status: mock`, and the model gets `MOCK_NOTE`: nothing really happened, so say it is switched off. A failure (an `error`, or a command that exits non-zero) gets `FAILED_NOTE`: another yes will not help, say what the error says. Both are fixed text like `RESULT_NOTE` (ADR-023), and the tool output stays in the tool message. A tool with `report_result: false` still gets the spoken "failed" phrase.
2. **Say what is switched off.** `run_start` logs `mocks`, and the bot warns once at startup with the tools that only pretend this run (`switched_off` in `harness/bot.py`). The Pi and checking-day commands add `pages=github`. Each publish still asks for a spoken yes, and a real publish returns its link.
3. **`export_table(sql, path, variable)`** in the workspace server writes one SELECT over the document tables into a `.js` or `.json` data file, up to 50,000 rows and 20 MB, using the agent's document scope as `query_table` does (ADR-056). The model never types rows. It is a local write that runs at once and keeps any replaced file in `.versions`, like `write_file` (ADR-028). Pipecat's Anthropic service logs a reply that stops for `max_tokens` or a refusal; the bot now writes it to the event log as `llm_incomplete`, and `run_report` lists it as `llm_cut_short`.
4. **Prompt r8.**
   - No answer, yes or no before the tool result that settles it.
   - For "the best", order with `LIMIT 5` and name every tie.
   - For prerequisites, read the whole table with `read_document` and count courses blocked through another course.
   - When a question has two meanings, answer both.
   - Page data comes from `export_table`.
   - Never end a reply on "I'll do X": make the call. After answering a question asked mid-build, keep building in the same reply.
   - Give the link `publish_site` returns, and say plainly when a result is a mock or a failure.
   - Words that sound like a name in the documents mean that name.
5. **Ties in `query_table`** (`servers/doc_tables.py`). For a query ending `ORDER BY <column> [ASC|DESC] LIMIT n`, the server fetches one more row. If that row has the same value in the ordering column as the last row kept, the result gets `tie_at_limit` with the column, the value, and how to ask again. The extra row is never returned.
6. **Keyterms per agent.** A built-in agent in `configs/agents.yaml` may list `keyterms`, and Flux gets them with the owner's (no extra cost: the keyterm add-on is already on). `me4` lists the demo documents' store, place and company names. Custom agents from the builder get none. Update the list when a new zip arrives.
7. **Tests and evals.**
   - New task cases: a mock publish said as a mock, and a failed open after a yes.
   - Unit tests for the notes, the tie flag, `export_table` (and its scope), the startup line and the keyterms.
   - Two demo questions now need every tied product and every blocked course (`must` in `bench/me4_eval.py`).

## Alternatives

- **Background builds through the delegate worker (ADR-035)**, so the agent builds while it answers other questions. That is the real fix for "build while I ask", but it is a larger change to how a turn works. Left for later. Fixes 3 and 4 should make a build finish in one reply instead.
- **Raise `max_tokens`** above 8,192. Haiku would only spend longer typing rows. `export_table` removes the need.
- **Refuse `LIMIT 1` in `query_table`.** A LIMIT 1 is right for "the newest row". The tie flag keeps the query and adds the fact the model missed.
- **Keyterms from every document's file name.** File names carry words such as "v2 no circular refs", which would bias Flux toward nonsense. A short list kept by hand is safer.

## Consequences

- The model hears about every held tool that ran: done, mock, or failed. That is one more LLM call after a failure, where before there was only a fixed phrase.
- A dashboard's data is exact and costs a few hundred tokens instead of thousands. A page's data files can be large, so `check_page` and the page grader read local files as before.
- The `me4` keyterms are tied to the demo documents. A different zip on the day needs its names added to `configs/agents.yaml`.
- Prompt r8 has not run live. A live run of the 38 demo questions costs about $0.13 and waits for Quiel.
- Building while the user asks other questions is still not possible. The agent can only carry on building after it answers.

## Sources

- Run `20261204-224540-f9e795`, Pi, Dec 4, 2026 (event log on the Pi, not in git).
- Pipecat 1.13.0, `pipecat/services/anthropic/llm.py`, `_handle_stop_reason`: logs "response incomplete, the model stopped for ..." for any stop other than `end_turn`, `tool_use` or `stop_sequence`. Read from the installed package.
- Anthropic Messages API, stop reasons: https://docs.anthropic.com/en/api/handling-stop-reasons

## Second Pi run (Dec 4, 2026, run `20261204-233933-36c59b`)

The yes now reached the policy and `publish_site` ran twice, but GitHub refused it both times. The Pi's `ME3_PAGES_TOKEN` was an old token (`401 Bad credentials`), while the Mac had a new one. The server reported every 401 and 403 as "It needs Contents read and write", which pointed at the wrong fix. The agent then told Quiel the publish "needed confirmation", even though `FAILED_NOTE` reached it.

A live text-mode probe on Haiku 5.5 with a refused token ($0.0006) explained the failure correctly. A fake voice run showed that after the yes, the tool message held `status: failed` and the error. So the mistake on the Pi was the model's reading, not a missing write-back.

Changes, approved by Quiel ("I think the agent needs to be able to say properly why it didn't work"):

- The server says what GitHub said. A 401 is an invalid or expired token, so make a new one. A 403 is a token that may not write to the repo.
- `FAILED_NOTE` says the user already said yes, so the tool ran and needs no confirmation, and that the reason is the error in its result field.
- `bench.doctor` (the network section) reads the publish repo with the token: one GET, nothing written. It fails on an invalid token, on a repo the token cannot see, or on a token that cannot write, and shows the token's expiry date.
- The Pi's `.env` now matches the Mac's, except its own phone bridge address. The old file is kept as `.env.bak-dec4`.
