# ME4 checking day

On the day, the agent answers questions about a zip of documents, sometimes with the web, and is judged on speed and on accuracy with references. Everything runs on the Pi. This is the order of steps. The design is in ADR-052 (ingest), ADR-053 (tables), ADR-054 (rerank trial), ADR-055 (the agent), and ADR-058 (the demo documents).

The course gave the demo documents on Dec 4, 2026: `me4.zip`, six fictional files (a 7-Eleven store workbook, a Mighty Mart workbook, a branch directory, a university org chart, curriculum, and course flowchart). They sit in `data/me4_demo_source/` on the Mac and the Pi and are indexed before the day. The answer may come from one or more documents plus the web.

## Before the day

1. Run the checks on the Pi: `uv run python -m bench.doctor --quick`.
2. Check the caps in `configs/providers.yaml`: `anthropic` for the answers, `anthropic_vision` ($1 a day) for scanned pages, `cartesia` for the voice. `uv run python -m bench.cost_ledger` shows what is spent today.
3. Web search uses Tavily only after Quiel approves it. Without `search=tavily` the `search` tool is a fake, and the agent should say it cannot look it up.
4. If Cartesia times out on the Pi, see `docs/quickstart-pi.md` (IPv6 on `wlan0`). Quiel changes that, not a script.
5. Check LibreOffice: `soffice --version`. The two workbooks have formulas with no saved values, and LibreOffice computes them at ingest (ADR-058). Without it the dashboards read as empty.
6. Run the demo question set on the Pi, typed, to see it answers before anyone speaks (about $0.12 for 38 questions):

   ```
   ME3_LIVE=1 ME3_TOOL_STAGES=search=tavily uv run python -m bench.me4_eval --eval-dir data/me4_demo_eval --questions bench/me4_cases/demo_questions.yaml --stages llm=anthropic
   ```

   It uses its own copy in `data/me4_demo_eval` (`docs/data-layout.md`), so the demo's index and workspace stay as they are.

## On the day

1. The zip is already in `data/me4_demo_source/me4.zip` on the Pi. A new zip on the day goes in the same place.
2. Index it again on the morning, so the 7-Eleven expiry figures, which use TODAY(), match the day. `--replace` moves the old `documents/me4` to `data/archive` first, so no old file lingers. The face shows the progress line while it runs.

   ```
   uv run python -m servers.doc_index --zip data/me4_demo_source/me4.zip --name me4 --replace
   ```

   The six demo files take about 15 s on the Pi, most of it LibreOffice recalculating the 7-Eleven workbook.

   On the Mac a 1 GB test corpus (6,192 files, a 2.7 million row CSV) takes about 73 s; expect two to three times that on the Pi. Search works from the first file, cheapest files first. It refuses paths that leave the folder, skips hidden files and `__MACOSX`, and stops past 4 GB unpacked. Every table (CSV, sheet, Word or slide table) also goes into `data/doc_tables.db` for `query_table`.

3. Start the bot with the ME4 agent. Questions can start straight away.

   ```
   ME3_WORKSPACE_LIVE=1 ME3_TOOL_STAGES=vision=anthropic,pages=github uv run python -m harness.bot --profile pi --agent me4 --stages stt=deepgram_flux,llm=anthropic,tts=cartesia --echo-cancel --ui
   ```

   Add `search=tavily` to `ME3_TOOL_STAGES` (comma separated) only once Quiel has approved it. `pages=github` publishes to the repo in `ME3_PAGES_REPO` after a spoken yes, and the reply gives the link; without it publishing is a mock and the agent says so. `ME3_WORKSPACE_LIVE=1` lets it open pages on the display. The startup log line "switched off this run" lists what is still a mock.

4. Scanned pages and picture slides are read in the background under the vision cap. A question that lands on a page still waiting has that page read first, in a few seconds.
5. If the room is noisy or the microphone fails, open the Chat tab on the face and type the question. A typed line is the same turn as a spoken one.

## What a good answer sounds like

One short sentence with the answer, then the source: "Fifty-two shipments were delayed, per the shipments log, March rows." Counts and sums come from `query_table`, so they are exact. Pages come from `local_search` and `read_document`. Facts about the organisation in the documents never come from the web.

## If something goes wrong

- **No answer at all:** `uv run python -m bench.run_report --live` shows the last run's timeline.
- **"Cannot read that page":** the vision cap is zero or reached, or the network is down. `uv run python -m bench.cost_ledger` shows which.
- **A table question answered from pages:** ask again with "how many" or "total". The prompt sends those to `query_table`.
- **A dashboard figure said to be missing:** the workbook was not recalculated. Check `soffice --version`, then index again with `--replace`. The log line says "recalculated with LibreOffice".
- **An expiry figure that looks off:** the workbook was indexed on another day. Each sheet's text says which day its formulas were computed for.

## Questions to expect

`bench/me4_cases/demo_questions.yaml` has 38, with gold answers: inventory figures (stock value, reorder list, best seller, in-transit orders), branches (counts by island, a manager by store code), the org chart and curriculum, logic over several facts (what failing a course blocks, a prerequisite chain), two documents at once (the two stores' prices, a manager the two files disagree on), documents plus the web (the supplier's parent company, a branch's province), a page to build, a page that needs a server, and two the documents cannot answer.
