# ME4 checking day

On the day, the agent answers questions about a zip of documents, sometimes with the web, and is judged on speed and on accuracy with references. Everything runs on the Pi. This is the order of steps. The design is in ADR-052 (ingest), ADR-053 (tables), ADR-054 (rerank trial), and ADR-055 (the agent).

## Before the day

1. Run the checks on the Pi: `uv run python -m bench.doctor --quick`.
2. Check the caps in `configs/providers.yaml`: `anthropic` for the answers, `anthropic_vision` ($1 a day) for scanned pages, `cartesia` for the voice. `uv run python -m bench.cost_ledger` shows what is spent today.
3. Web search uses Tavily only after Quiel approves it. Without `search=tavily` the `search` tool is a fake, and the agent should say it cannot look it up.
4. If Cartesia times out on the Pi, see `docs/quickstart-pi.md` (IPv6 on `wlan0`). Quiel changes that, not a script.

## On the day

1. Copy the zip to the Pi, for example into `~/me4.zip`.
2. Unpack it and run the fast pass. The face shows the progress line while it runs.

   ```
   uv run python -m servers.doc_index --zip ~/me4.zip --name me4
   ```

   On the Mac a 1 GB test corpus (6,192 files, a 2.7 million row CSV) takes about 73 s; expect two to three times that on the Pi. Search works from the first file, cheapest files first. It refuses paths that leave the folder, skips hidden files and `__MACOSX`, and stops past 4 GB unpacked. Every table (CSV, sheet, Word or slide table) also goes into `data/doc_tables.db` for `query_table`.

3. Start the bot with the ME4 agent. Questions can start straight away.

   ```
   ME3_TOOL_STAGES=vision=anthropic uv run python -m harness.bot --profile pi --agent me4 --stages stt=deepgram_flux,llm=anthropic,tts=cartesia --echo-cancel --ui
   ```

   Add `search=tavily` to `ME3_TOOL_STAGES` (comma separated) only once Quiel has approved it.

4. Scanned pages and picture slides are read in the background under the vision cap. A question that lands on a page still waiting has that page read first, in a few seconds.
5. If the room is noisy or the microphone fails, open the Chat tab on the face and type the question. A typed line is the same turn as a spoken one.

## What a good answer sounds like

One short sentence with the answer, then the source: "Fifty-two shipments were delayed, per the shipments log, March rows." Counts and sums come from `query_table`, so they are exact. Pages come from `local_search` and `read_document`. Facts about the organisation in the documents never come from the web.

## If something goes wrong

- **No answer at all:** `uv run python -m bench.run_report --live` shows the last run's timeline.
- **"Cannot read that page":** the vision cap is zero or reached, or the network is down. `uv run python -m bench.cost_ledger` shows which.
- **A table question answered from pages:** ask again with "how many" or "total". The prompt sends those to `query_table`.
