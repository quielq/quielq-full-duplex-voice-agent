# ADR-062: PDF and spreadsheet exports, the real conversation for held tools, and quieter work

Status: accepted. Quiel asked for PDF and CSV or sheet exports and a review of what slowed the Dec 5 session down, then approved items A to E ("Yes, do A to E"). Built and tested on fakes. The live check (E) is below.

## Context

Run `20261205-104308-cb01d3` on the Pi (me4 agent, prompt r9, 19 turns, 50 minutes, $0.33):

- Opens and publishes were reported right after the yes. One question per action held (ADR-061).
- Asked to "export this HTML file to PDF" and "export the tables to Sheets", the agent said it could not. It then wrote JSON files, and asked a second question to run a `bash` command that only printed "placeholder". Seven turns ended with no result.
- In the middle of the Mighty Mart build the device said "Sorry, I had trouble with that. Could you say it again?". The cause was Pipecat's `TTS context ... completed with no audio`, which is one sentence with nothing to say. Quiel answered "No. I didn't say anything. Just continue."
- The chart build spoke six lines in 69 s, though r9 allowed two.
- "Open the seven eleven dashboard again" called `serve_status`, then `list_files`, with two spoken lines, before the open.
- The new `llm_context` lines showed the cause that ADR-061 could not find. **Every write-back logged `write_back_missed`.** With Flux's eager end of turn (ADR-046), Pipecat runs the reply on a provisional copy of the context (`_run_speculative_inference`). A tool call from a confirmed speculation carries that copy as `params.context`, but the assistant aggregator writes the tool message to the real context. So the policy rewrote, and added the read-back question and the yes to, a copy that nothing read. The model kept seeing `needs_confirmation` after the tool had run. ADR-061's scripted check had no eager turns, so it passed there.
- "Can you open the page?" got "I've asked your device to confirm" with no tool call. The open asked two minutes earlier had expired, and the model never saw that it had expired, because of the same miss.
- The publish reply was flagged as 9.9 s slow, but "Okay, publishing now" started 0.4 s after the yes. The 9.9 s is the GitHub upload plus one model call. Nothing to fix.

## Decision

A. **`export_pdf(page, path, orientation)`**, a new workspace tool.
   - It prints a workspace page to a PDF in the workspace with headless Chromium: `/usr/bin/chromium` on the Pi (it ships with Raspberry Pi OS), Google Chrome on the Mac. Charts the page's scripts draw are included, which LibreOffice cannot do.
   - It has no network: every host name fails to resolve (`--host-resolver-rules`), and every request goes to a closed proxy port. So pictures from other sites are left out.
   - The browser gets a fresh profile in `.tmp`, an environment with no secrets, a 40 s limit, and 4 s for scripts. The page size is set by a hidden copy of the page with an `@page` rule. Both the copy and the profile are removed afterwards.
   - It is a mock unless `ME3_WORKSPACE_LIVE=1`, like the other tools that run a program. It does not use `servers/sandbox.py`: Chromium cannot start under its deny-by-default profile on the Mac. The page's scripts run inside Chromium's own renderer sandbox, with less reach than `open_in_browser`, which already shows the same page in the user's own browser.
   - Policy: `auto`, `undo_s: 0`, and the replaced file is kept in `.versions`, like `write_file` (ADR-028).

B. **`export_table` writes `.csv` and `.xlsx` too.**
   - A `.csv` file is UTF-8 with a byte-order mark, so Excel reads it.
   - An `.xlsx` file gets one sheet per call (`sheet`, up to 31 characters), and keeps the workbook's other sheets, so several tables make one workbook. Each sheet has a bold header row that stays in view, a filter on every column, and fitted widths.
   - Text that a spreadsheet would run as a formula (starting with `= + - @`, a tab, or a return) gets a leading quote, so document text never runs (OWASP, CSV injection).
   - Writing into Google Sheets directly is left out: it needs a Google Cloud project, an OAuth login, and its own publishing rules. Google Sheets imports the `.xlsx` file.

C. **Getting the files out.**
   - The project card lists `.pdf`, `.csv` and `.xlsx` files in their own "Exported" row.
   - `open_in_browser` also opens a `.pdf` from the workspace, after the same spoken yes. This widens ADR-026 by one file type, which is a document format, not a command or an address. On the Pi it opens in Chromium, because the desktop's default for PDF is LibreOffice Draw.
   - `publish_site` sends `.pdf`, `.csv` and `.xlsx` files too, so a published page can link its own downloads.

D. **What slowed the session down.**
   - **The real conversation.** `ToolPolicy.context` is the bot's own `LLMContext`. The write-back, the read-back question, the short yes, and template replies all go there, never to the copy a call carries. This is the fix ADR-060 and ADR-061 were looking for.
   - **A silent sentence is not an error.** One `TTS context ... completed with no audio` no longer speaks the error phrase or starts a network probe. Several in a row (Pipecat's permanent error) still do.
   - **Quiet work.** `PreambleFilter` gets the turn id. Once the model has said a line in a user turn, each later response in that turn is held until it ends. It is dropped if it calls another tool, and said if it ends the job. A build says its first line and its last. The first line of a turn is never held, so a plain answer, or the answer after one quick tool, is not delayed. Dropped lines are logged as `preamble_dropped` with `quiet: true`.
   - **Open by name.** `open_in_browser` takes a project's folder name and opens its `index.html`. A wrong name returns the projects with an `index.html`, newest first. r10 says to call it straight away by name and never to look first.
   - **An expired question says so.** The timed-out result carries a note: nothing is waiting, and asking again means calling the tool again.

E. **A live scripted check on the Mac**, recorded below.

Prompts: research r10 and VIA v7 name the export tools, say to put exports in the project folder and name each file, and never to run a placeholder command.

## Alternatives

- **LibreOffice for the PDF.** It is installed on the Pi for workbook recalculation (ADR-058), but it does not run the page's scripts, so the charts would be missing.
- **Run Chromium inside `servers/sandbox.py`.** It does not start under the Mac profile. Widening that profile for a browser would weaken the boundary for `bash` too.
- **Refuse `serve_status` when the request is to open a project.** The harness cannot tell the request from the call. Opening by name removes the reason to look first.
- **Hold every response (`hold_all`).** It cost 459 ms at first audio on every turn (ADR-055). Holding only after the first line keeps that cost off ordinary answers.
- **Turn off eager end of turn.** It saves 159 to 355 ms (ADR-046). Writing to the real context fixes the cause instead.

## Consequences

- PDF export needs Chromium or Chrome. The doctor does not check for it yet, and the tool says so plainly when it is missing.
- The end of a long job is said once that response has finished, about a second later than it would have streamed.
- Model text dropped by quiet work never reaches the TTS, so it is not in the context. The event log keeps it (`reply_text`, `preamble_dropped`).
- Prompts r10 and v7 have not run on the Pi.

## Sources

- Run `20261205-104308-cb01d3`, Pi, Dec 5, 2026 (event log copied with `bench.pi_logs`, not in git).
- Pipecat 1.13.0, read from the installed package. In `processors/aggregators/llm_response_universal.py`, `_run_speculative_inference` builds the provisional `LLMContext`. In `services/llm_service.py`, a call from a confirmed speculation runs as an ordinary one. In `services/tts_service.py`, `_on_audio_context_completed` reports one silent context as a non-permanent error.
- Chromium command-line switches `--print-to-pdf`, `--no-pdf-header-footer`, `--virtual-time-budget`, `--host-resolver-rules`: https://peter.sh/experiments/chromium-command-line-switches/
- OWASP, CSV injection: https://owasp.org/www-community/attacks/CSV_Injection
- openpyxl worksheet filters and freeze panes: https://openpyxl.readthedocs.io/en/stable/filters.html

## Live check (E), Dec 5, 2026

One scripted text session on the Mac: the me4 agent on Haiku 5.5, fake speech in and out, with a real `open_in_browser` and `export_pdf` (`ME3_WORKSPACE_LIVE=1`). It worked on a copy of the Pi's Mighty Mart dashboard. Cost $0.0054, through the ledger. Run `20261205-115748-1071f0`.

- "Open the mighty mart dashboard": `open_in_browser("mighty-mart-dashboard")` straight away, with no `list_files` or `serve_status` first. One question, then "The Mighty Mart dashboard is open in your browser now."
- "Export the dashboard to PDF, and put the categories and inventory tables in one Excel workbook":
  - It said one line, then `list_files`, `list_tables`, `export_pdf` (landscape, 17 pages, 1.8 MB) and two `export_table` calls into one `.xlsx`, with nothing spoken between them. Then one line naming both files and their row counts.
  - The PDF's first page has the stat cards, both bar charts, and the pie chart that `app.js` draws.
  - The workbook has an Inventory sheet (1,395 rows) and a Categories sheet (14 rows), each with filters on every column and a frozen header row.
- "Open the PDF": one question, then "The PDF is open in your browser now."
- Left as is: before exporting it still looked around with `list_files` and `list_tables`, silently. The eager-turn fix is covered by a unit test only: a text session has no eager turns. It needs a mic run with Flux, on the Pi.
