# ADR-052: Two-pass ingest for the ME4 document zip

Status: accepted. Quiel approved it on Dec 2, 2026. Built, and run live on the Mac on Dec 2: the vision pass read all 910 practice pages, and a 1 GB test corpus ingested in 73 s. Not yet run on the Pi. Sources at the end.

## Context

ME4 gives us a zip of mixed documents on the checking day (office files, md, pdf, csv, pptx, possibly about 1 GB, with diagrams and scanned pages). The agent must answer from them quickly, with a page or slide reference. Everything runs on the Pi, ingest included, and the time from getting the zip to the first question is unknown, so ingest has to be useful within minutes and keep improving after that.

The baseline (73 questions, Nov 25, PR #26) scored 41 of 73. The misses that come from ingest, not from the model:

- **pptx: 0.** `servers/documents.py` does not read pptx at all (`DOCUMENT_TYPES` has no `.pptx`).
- **docx tables: 0.** `extract_text` reads paragraphs only, so every table in a Word file is lost.
- **Scans: 0.** pypdf finds no text on 907 of the 908 pages of the 1905 report, and cannot decode its JBIG2 images without `jbig2dec`.
- **Charts.** On the ADB outlook pypdf turns chart labels into glyph names (569 of them, such as `/five.tab/period.tab/four.tab`).
- **No page citations at all.** The index stores path, title, section, and text. A chunk does not know its page or slide, and `read_document` pages are 12,000 character slices, not real pages.

A trial on the four public reports (Mac, M-series, same files as `bench/me4_cases`):

| Report | pypdf ms/page | pypdfium2 ms/page | Glyph names (pypdf / pdfium) |
| --- | --- | --- | --- |
| ADB outlook | 278 | 19 | 569 / 0 |
| JICA study | 16.1 | 3.3 | 0 / 0 |
| World Bank update | 11.7 | 1.5 | 0 / 0 |
| 1905 scan (908 pages) | 907 empty | 907 empty | n/a |

pypdfium2 gives the real chart numbers on ADB page 2 ("5.4 5.4 5.3 4.8 7.6 ...") and renders the JBIG2 scan page 13 at 150 dpi (838 by 1330) in 0.03 s, and the image is clearly readable. Pi timings are not measured yet.

## Decision

Ingest runs in two passes over one index. Search works from the first file onward.

### 1. Intake

A new `ingest_zip` step (a harness command, not a model tool) unpacks the zip into `data/documents/me4/`. It refuses paths that leave the folder (zip slip), skips `__MACOSX` and hidden files, and stops at a size limit set in the profile. Then it starts the fast pass.

### 2. Fast pass: local, no API calls

Three parse processes (a `ProcessPoolExecutor`; "process", because "worker" already means Pipecat's `PipelineWorker` and the delegate worker) read files. One writer puts their chunks into SQLite, because SQLite has one writer. Each file is committed on its own, so search finds it straight away.

Files are queued cheapest first: md and txt, then docx and pptx, then PDFs by size, then csv and xlsx. A question asked during ingest then most likely finds the prose files already in.

Per format:

- **PDF: pypdfium2**, one chunk set per page, each tagged with its page number.
- **docx: python-docx**, paragraphs and tables in document order. A table row becomes one line with its column names, as csv rows already do (`csv_rows`).
- **pptx: python-pptx** (already a dependency since PR #25), per slide: title, text boxes, tables, and speaker notes, tagged with the slide number.
- **xlsx: openpyxl**, per sheet, rows with column names, tagged with the sheet name.
- **csv, md, txt**: as now.

Each chunk gets a location: `page 7`, `slide 4`, or `sheet trucks`. Chunks never cross a page or slide, so the location is exact.

### 3. Second pass: vision for what has no text

The fast pass marks units that need eyes:

- a PDF page with under 40 characters of text and an image on it;
- a pptx slide whose pictures carry no text near them;
- an image file in the zip.

A background task renders each one with pypdfium2 at 150 dpi (or reads the image), sends it to **Claude Haiku 5.5** to write out the text and describe any chart with its numbers, and indexes the reply as chunks with the same location and `source: vision`.

- Haiku 5.5 takes images (`image_input: supported`, checked on the Models API Dec 1).
- It costs $0.10 per million input tokens and $0.50 per million output tokens up to 100K tokens. Images cost about one token per 28 by 28 pixel patch, so a 838 by 1330 page is about 1,400 input tokens.
- With about 400 output tokens, a page costs about $0.0003, and the 908 page scan about $0.30. This is an estimate, to be checked on the first paid trial.
- Every call goes through `bench/cost_ledger.py` under a new stage `vision=anthropic` with its own daily cap. A cap of zero leaves the pages unread, and the agent says it cannot read them.
- Calls run four at a time, in queue order.
- **On demand.** When the agent searches or reads a document that still has pages waiting, those pages jump the queue, so the answer comes in seconds, not after the whole backlog.

The Batch API is half the price, but its replies can take hours. It is used for practice runs only, never on the checking day.

### 4. Index changes

- `chunks` gains `loc` and `source` columns, both unindexed. The old index is dropped and rebuilt once, as ADR-050 did.
- `files` gains a `status`: `indexed` or `failed`, so a broken file is not read again until it changes. Pages waiting for vision sit in a new `vision` table (`pending`, `working`, `done`, `failed`, with a priority), and `list_documents` and `local_search` report how many are waiting.
- `local_search` returns `loc` with every hit, so the agent can say "World Bank update, page 7".
- `read_document` takes a real page, slide, or sheet for paged documents. The 12,000 character slices stay for plain text.
- Ingest writes `ingest_progress` events (files done, pages waiting for vision). The face shows one progress line from them, display only, as ADR-051's cards are.

### Not in this ADR

Tables as read-only SQL (ADR-053), reranking (ADR-054), and the ME4 agent's prompt and tools come next, each with its own plan.

## Alternatives

- **Keep pypdf.** It is 7 to 15 times slower per page, produces glyph names on charts, and cannot decode the scan. Rejected.
- **PyMuPDF / pymupdf4llm 2.2.** It is fast and good at layout, but AGPL, and version 2.2 pulls in onnxruntime, networkx, and numpy. That is a heavy install on the Pi for what pypdfium2 already gives us (BSD-3 / Apache-2.0, no dependencies, aarch64 wheels). Rejected.
- **Docling.** It scores the highest accuracy on opendataloader-bench (0.88), but at about 0.76 s per page on a desktop CPU. On the Pi, 1 GB of PDFs would take hours. Rejected for the checking day. It could still be used offline to make gold answers.
- **markitdown.** It covers many formats under MIT, but loses page and slide numbers, which the citations need. Rejected.
- **Local OCR as the main second pass (Tesseract or RapidOCR on the Pi).** It is free and works offline. But it is slower per page on the Pi, cannot describe charts, and RapidOCR brings opencv. It is kept as the fallback when the vision cap is zero or the network is down, to be measured before it is built.
- **Vision on every page.** It costs more and takes longer, and gains nothing on pages that already have good text. Rejected.
- **Send whole PDFs to Claude (`pdf_input`).** There is a 600 page limit per request, and it is paid again on every question. Nothing is left in the index for search. Rejected.
- **Embeddings or a vector index.** Only VAD, Smart Turn, and audio run locally. Recent results also show BM25 holding up at scale (sources). Revisit in ADR-054 if reranking does not close the gap.

## Consequences

- The pptx, docx table, and chart questions should pass on the fast pass alone. Scans pass once the vision pass reaches their pages, or straight away through on-demand vision.
- Every answer can carry a page, slide, or sheet. The eval's `cited` score becomes meaningful.
- The vision pass spends money in the background. The cap, the ledger, and the on-demand order keep that bounded and spent where questions land.
- New dependency: `pypdfium2` (pinned). pypdf stays for the tests that already use it.
- The index is rebuilt once after the upgrade.

## As built (Dec 2, 2026)

- `servers/documents.py` returns units with locations. `servers/doc_index.py` holds the index, the fast pass, the lock that keeps one fast pass running at a time, and the zip intake (`python -m servers.doc_index --zip`). `servers/vision.py` holds the readers (fake, Haiku 5.5) and the queue.
- The `vision` stage defaults to `off`. Live calls use thinking off and effort low, because copying text needs no reasoning. The `anthropic_vision` cap is $1.00 a day, confirmed by Quiel on Dec 2, 2026.
- While the zip ingest runs, a docs server skips its own indexing and searches what is already in. It does not wait.
- The face shows "Reading documents: 12 of 40 files", then "Reading 37 scanned pages", from `data/ingest_progress.json`.
- Mac timing: the practice corpus plus the four public reports (12 files, 71 MB) take 1.3 s with one parse process and 1.0 s with three. 910 units wait for vision: 907 scan pages, the 2-page memo, and the chart slide.
- Live vision, Dec 2 (Mac, Haiku 5.5, four calls at a time):
  - All 910 units were read, for $0.75.
  - That is about $0.0008 a unit, more than twice the estimate. Dense scan pages return about 900 output tokens, not 400, and a 150 dpi page is about 2,360 input tokens, not 1,400.
  - The read speed was about 2.7 s a page across the four calls.
  - The chart slide came back with every bar value, and the memo with the rent and the site.
- Two faults showed up in that run and were fixed:
  - pdfium is not thread safe. Four threads rendering at once failed 898 pages. Every pdfium call now takes one process-wide lock.
  - One run stalled for ten minutes on API calls that never answered, under the SDK's default timeout. Calls now time out after 60 s and retry twice.
- **The 1 GB test, Dec 2 (Mac, 3 parse processes, vision off).** The corpus generator made 6,192 files and 1.0 GB: 600 old shipment logs of 20,000 rows each, 5,500 meeting notes, a 170 MB shipments table of 2.7 million rows, the fleet workbook, and the four public reports. Two faults showed up, both fixed:
  - **Memory.** The fast pass submitted every file at once and kept each parsed file until the end. The parsers outran the one writer, so the writer grew to about 9 GB and swapped. Now at most two parsed files per parse process wait for the writer, and each is dropped once written.
  - **A quadratic delete.** Before writing a file, the writer deleted that file's old chunks by path. The FTS table cannot index its path column, so each delete scanned the whole index (12 s a file at 3 GB). It now deletes only when the file was indexed before.
  - Before the fixes the run took 49 minutes. After them it took 194 s with a 219 MB peak, and 73 s with a 150 MB peak once CSVs over 1 MB keep only a sample searchable (ADR-053). The index is 372 MB, and the tables 1.0 GB.
  - The Pi has not run it yet. The writer is the limit (CPU time about equal to wall time), so expect two to three times the Mac's 73 s.
- For a 1 GB zip full of scans, cost and time scale with pages: about $0.80 and 45 minutes per 1,000 pages. Reading on demand keeps an answer to seconds in the meantime.

## Verification plan

1. Unit tests on fakes: page and slide locations, docx tables, pptx notes, queue order, a zip slip refused, the vision stage faked, and a cap of zero leaving pages pending.
2. Time the fast pass on the Mac, then on the Pi, over the practice corpus plus the four public reports (Pi run started by Quiel or in a Terminal tab Quiel can watch).
3. A paid vision trial on 5 scan pages, after asking. Check the cost per page against the estimate above, then the 908 page run, after asking again.
4. Rerun `bench.me4_eval` (73 questions) and compare by kind with the Nov 25 baseline.

## Sources

- pypdfium2 5.15.2 on PyPI (Nov 9, 2026), licence and wheels: https://pypi.org/project/pypdfium2/
- PyMuPDF 2.2 on PyPI (Nov 25, 2026), licence and dependencies: https://pypi.org/project/PyMuPDF/
- Claude vision, image token cost: https://platform.claude.com/docs/en/build-with-claude/vision
- Claude pricing (Haiku 5.5 $0.10 / $0.50 per million tokens): https://platform.claude.com/docs/en/about-claude/pricing
- BM25 at scale: https://huggingface.co/papers/2607.26497
- Is grep all you need: https://arxiv.org/abs/2605.15184
- Docling and pymupdf4llm speed and accuracy: opendataloader-bench (project README).
