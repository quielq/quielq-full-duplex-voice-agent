# ADR-058: Ready for the ME4 demo documents (recalculated workbooks, total rows, label lines)

Status: accepted. Quiel approved the plan on Dec 4, 2026 ("Yes, go ahead"). Sources at the end.

## Context

On Dec 4 the course gave the real ME4 documents: `me4.zip` with six fictional files about a 7-Eleven store, a rival store (Mighty Mart), a branch directory, and a university (org chart, curriculum, course flowchart). The task stays the same: "answer the query based on the facts stored in the documents", from one or more documents plus outside sources such as the web. The files are downloaded and indexed on the Pi before the demo.

Running them through the ADR-052 ingest found three gaps the practice corpus never had:

1. **The two workbooks have formulas but no saved results.** They were written by a script and never opened in Excel, so every computed cell (the dashboard, totals, margins, the reorder report, status columns) is a formula with no value. openpyxl with `data_only=True` reads all of these as empty, so the agent could not answer "what is the total stock value" from the dashboard, and `query_table` saw NULL columns.
2. **Total rows in tables.** The branch directory's summary table ends with a `TOTAL` row. It went into `doc_tables.db` as a fourth island, so `SUM(t_24_7_stores)` gave 128, twice the real 64.
3. **Labels on their own line.** The org chart PDF puts each title on one line and the name on the next ("Chancellor" then "Dr. Amara V. Reyes"). A search snippet built around the matching line stopped at the title, so the agent said the name was not given.

## Decision

### Recalculate workbooks at ingest (`servers/xlsx_recalc.py`)

- `needs_recalc` scans each sheet's XML for a formula cell with no value. Only such workbooks are touched; a workbook saved by Excel is read as before.
- LibreOffice headless recalculates it: `soffice -env:UserInstallation=<temp profile> --headless --calc --convert-to xlsx`. A temporary profile per run, so a parallel parse or an open LibreOffice window cannot lock it.
- The original file is never changed. The result goes to `data/xlsx_recalc/<content hash>-<day>.xlsx`, and older days of the same file are deleted. It is a cache: deleting the folder costs one recalculation per workbook.
- **TODAY() is computed on the ingest day**, as Excel would on opening the file. The 7-Eleven workbook's expiry columns depend on it, so each sheet's text starts with "Formula values computed on <day>, the day this workbook was indexed", and the agent can say so. Re-indexing on the demo morning makes the expiry figures match that day.
- LibreOffice is found from `ME3_SOFFICE`, then `soffice` or `libreoffice` on the PATH, then the Mac app. The Pi already has it at `/usr/bin/soffice` (LibreOffice 7.4, Raspberry Pi OS); the 7-Eleven workbook took 11 s there. With no LibreOffice, or if it fails, the file is read as saved and a warning names the gap.

### Commands in the sandbox read the computed copy too (Pi)

A served page reads the document itself (ADR-057), and before this it got the original workbook, with every formula column empty. Now, when LibreOffice computes a workbook, `xlsx_recalc` also writes the original's size beside the copy (`<hash>.json`). When `bash` or `serve` starts, `computed_copies` lists each workbook under the agent's documents that has a cached copy: it hashes only files whose size matches a note, and never starts LibreOffice, so a command never waits for it. On the Pi, `bwrap` mounts each copy read-only over the original's path, after the documents folder, so a server opening `$DOCUMENTS/.../file.xlsx` sees the computed values with no change to the prompt. An original outside what the command may read is never mounted. `sandbox-exec` on the Mac cannot remap a path, so on the Mac a command still reads the original; the demo runs on the Pi. If the lookup fails, the command runs as before, on the originals.

Checked on the Pi on Dec 4 (branch `feat/sandbox-computed-workbooks`, through `bwrap` as `serve` runs it): the same barcode server now returns Total Qty 51, Item Status OK, and Expiry Status OK for Coca-Cola Can 330ml, matching `doc_tables.db`; before, all three were empty.

### Drop total rows from tables (`servers/documents.py`)

`as_table` drops a row whose first cell is only "Total", "Totals", "Grand total", or "Subtotal" (with an optional colon), and a table left with too few rows is not a table. The row stays in the document text, so search can still quote it. Only the SQL table loses it, so a `SUM` counts each row once.

### Snippets keep the line after a short label (`servers/tasks/docs/server.py`)

When a matching line is shorter than 60 characters, the snippet also takes the next line, so a label brings its value. The 500 character snippet budget is unchanged.

### `doc_index --replace`, and `--rebuild` reindexes every folder

- `--replace` moves the folder's old files to `data/archive/documents_<name>_<time>` before unpacking the zip, so an old practice file cannot linger in the demo index. Nothing is deleted.
- `--rebuild` empties the whole index, so it now indexes every folder under `documents/` again, not only `--name`. Before, a rebuild for `me4` left the five other agents with no index until their next ingest.

### Prompt r7

Two misses on the demo set were reasoning, not retrieval. The agent named a region when asked for a province, and it listed only the courses that need AI 202 directly, not the ones further down the chain. One sentence was added: answer exactly what was asked, finding the missing part on the web, and follow rule chains such as prerequisites to their end.

### A demo question set

`bench/me4_cases/demo_questions.yaml` has 38 questions a checker might ask, in ten kinds: inventory figures, branches, the org chart, the curriculum, logic over several facts, two documents at once, documents plus the web, a static page, a served page, and questions the documents cannot answer. Each gold answer was computed with SQL over the recalculated workbooks or read from the PDF and docx text. The expiry questions are left out because TODAY() moves them. `bench.me4_eval --eval-dir data/me4_demo_eval` runs them against a separate copy, so the demo's own `data/` is untouched. A build question may now give its own `row_id` pattern (a SKU here, a truck id in the practice set), and a ref its spoken `title`.

## Results (Mac, Haiku 5.5, Tavily, Dec 4, 2026)

- Run `20261204-192435-anthropic` (prompt r6, before the fixes): 30 of 38. Two misses were wrong gold answers of mine (28 products sit at or below their reorder point, not 27; the supplier's name as the grader spells it), and the build page was right but the grader only counted truck ids.
- Run `20261204-193019-anthropic` (prompt r7, all fixes, index rebuilt): **37 of 38** right, $0.13 for the 38. First audio p50 2.0 s, full reply p50 3.5 s and p90 8.3 s. Web source right on 2 of 2. With each ref's spoken title in the grader (the file name has "v2 no circular refs", which nobody says), the document is named in 35 of 38 and the document and sheet or page in 28 of 38.
- The miss was the served page (a barcode lookup over 1,555 products). Four more tries: right in 3. Of the two misses over five tries, one tried to export the rows with a `bash` script, against r6, and the other wrote the server and then asked before a harmless `bash` check, which a spoken yes would have answered.
- A server that reads a formula-only workbook with openpyxl got empty computed columns, since it read the original, not the recalculated copy. Fixed on the Pi by the overlay above; on the Mac it still reads the original.

## Results on the Pi (Dec 4, 2026)

Branch `feat/me4-demo-documents` at `ffcbdc1`. Indexing the six files with `--replace` took 6.7 s, with both workbooks recalculated by LibreOffice 7.4. The figures checked by SQL match the Mac (64 stores open 24/7, stock value 2,727,742.23).

Run `20261204-194554-anthropic`, the 38 questions, typed: **35 of 38**, $0.092. First audio p50 1.9 s, full reply p50 3.1 s and p90 8.5 s. The document was named in 34 of 38, and the document and place in 29. After the run the Pi was at 58.7 C, not throttled, with 7.3 GB of memory free.

- `na_sales_2025`: the answer was right ("no 2025 total") but offered the 30-day figure as well, and a reply with a number fails the "not found" rule. Counted as a miss.
- `logic_fail_ai202`: the r6 miss again (only the direct prerequisite). r7 fixed it on the Mac once, so it is not reliable.
- `uni_units`: the agent counted course rows itself (71) instead of quoting the 51 the curriculum states.
- The Pi's `/usr/bin/python3`, which the sandbox runs, has no openpyxl, so a served page that reads a workbook fails to start there. Not a code change: `python3-openpyxl` 3.0.9 was installed from apt on Dec 4 at Quiel's request (with its dependencies `python3-et-xmlfile` and `python3-pytest`). Checked through `bwrap` as `serve` runs it: a server reading the 7-Eleven workbook from `DOCUMENTS` was ready in 1.0 s, loaded 1,555 products, and returned Coca-Cola Can 330ml at 45.43 for its barcode. Its formula columns (Total Qty, Item Status, Expiry Status) came back empty, as expected: the server reads the original file, not the recalculated copy. That led to the overlay above (Quiel: "Yes, make it").

## Alternatives

- **Compute the formulas in Python** (the `formulas` or `pycel` packages). They cover a subset of Excel functions and add a dependency; LibreOffice is already on the Pi and computes what Excel would.
- **Ask for workbooks saved by Excel.** The demo files are given as they are.
- **Teach the model to compute the dashboard itself with SQL.** It can for sums, but the workbooks' own formulas (the reorder status, days of cover) define the figures the checker reads, so reading them is safer.
- **Drop total rows by content (a row equal to the sum of the rest).** Slower, and a real row can happen to equal the sum; the label is what marks a total.

## Consequences

- The Pi needs LibreOffice for the demo workbooks. It has it; `bench.doctor` does not check it yet.
- Expiry figures hold for the day of the ingest. Re-index on the demo morning with `--replace`.
- Ingest of a formula-only workbook takes about 11 s longer on the Pi, once per day.
- Prompt r7 was checked on the 38 demo questions only. The 78 practice questions were not rerun (Quiel: no need to rerun the evals), so r7 is unmeasured there.

## Sources

- LibreOffice command line parameters (`--headless`, `--convert-to`, `-env:UserInstallation`): https://help.libreoffice.org/latest/en-US/text/shared/guide/start_parameters.html, checked Dec 4, 2026, and `soffice --help` of 7.4 on the Pi.
- openpyxl reads cached values only with `data_only=True` and never computes formulas: https://openpyxl.readthedocs.io/en/stable/usage.html (Using number formats / Read an existing workbook), checked Dec 4, 2026.
