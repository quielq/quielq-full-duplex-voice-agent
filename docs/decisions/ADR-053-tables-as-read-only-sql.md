# ADR-053: Tables as read-only SQL for document agents

Status: accepted. Quiel approved it on Dec 2, 2026, and it is built on fakes. Sources at the end.

## Context

ME4 asks questions that need arithmetic over tables: counts, sums, and filters over a CSV of shipments or a sheet of trucks. The Nov 25 baseline got 9 of 15 CSV and xlsx questions right, and every miss was a count or a sum. The Dec 2 rerun, after ADR-052, got 8 of 15: the sums over the 20,000 row CSV fell to 3 of 10, as the agent now says plainly that keyword search cannot count. Search returns five snippets, and `read_document` returns 12,000 characters at a time. A 20,000 row CSV is about 150 pages of that, so the model either reads a sample and guesses, or gives up. Even when it has every row, adding 300 numbers in its head is unreliable.

The ME4 zip may be about 1 GB, and CSVs are the likeliest bulk. Tables also sit inside Word files (the Q3 revenue table) and slides.

## Decision

The fast pass (ADR-052) also loads every table into a second SQLite file, `data/doc_tables.db`, and document agents get two more read tools.

### Loading

- **Sources:** each CSV, each xlsx sheet, and each table in a docx or pptx with a header row and at least two data rows.
- **Names:** one SQL table per source, named from the file and sheet in plain words, for example `shipments_2026` or `fleet_register_trucks`. Columns are named the same way (`origin_hub`), and the original header is kept in a catalog.
- **Types:** each column is read as a number when every non-empty value parses as one, after removing thousands separators, currency words, and percent signs. Otherwise it is text. ISO dates stay as text, so `substr(date, 1, 7) = '2026-03'` works.
- **Catalog:** a `catalog` table lists each SQL table with its file, location (`sheet trucks`, `table 2`), columns, original headers, and row count.
- **Speed:** rows go in with one `executemany` per table inside the writer's transaction. A changed file replaces its tables.

### Tools

- `list_tables()`: the catalog for the tables in scope, with three sample rows each, so the model sees the values it will filter on (for example, whether a hub is spelled `Iloilo` or `ILOILO`).
- `query_table(sql)`: runs one SELECT and returns up to 200 rows, the columns, and the files and sheets the query touched, so the answer can cite them.

### Guardrails

Model-written SQL is enforced in the server, never only in the prompt (ADR-039):

- The database is opened read-only (`mode=ro`), with `PRAGMA query_only`.
- An authorizer allows only `SELECT`, reads, and functions. It refuses any table outside the agent's scope, so ME3_DOC_SCOPE holds for SQL as it does for paths.
- One statement per call.
- A progress handler stops a query after 3 seconds.
- Results stop at 200 rows and 20,000 characters.

Both tools carry `readOnlyHint: true`, `destructiveHint: false`, `idempotentHint: true` and `openWorldHint: false`. They need no tool policy entry.

### Prompt

The ME4 agent's prompt says: for counts, sums, averages, and "how many", call `list_tables`, then `query_table`, and give the file and sheet. Read rows only to quote them.

### Rule changes

CLAUDE.md says a document agent "sees only the four read tools". That becomes six. The builder still cannot grant other tools.

## Alternatives

- **Keep reading pages.** This is what failed: 6 of 15 missed. Rejected.
- **DuckDB.** It queries CSV in place and is faster on large files. But it is a new dependency of about 40 MB, and reading xlsx needs an extension that downloads at run time, which breaks the no-outside-requests rule on the Pi. SQLite is in the standard library. Kept as the fallback if loading a large CSV is too slow on the Pi.
- **Python or pandas through `bash`.** `bash` is live only with ME3_WORKSPACE_LIVE and the sandbox, it asks before running anything, and it is slower per turn. Rejected for questions about documents.
- **A `calculate` tool over numbers the model copies.** It still needs the model to find and copy every row. Rejected.
- **Precomputed summaries per table.** They cannot cover filters no one predicted. Rejected.

## Consequences

- Count and sum questions should become one or two tool calls with an exact answer and a file and sheet to cite.
- The agent's prompt and tool list grow by two tools, about 300 tokens, which is cached.
- The fast pass takes longer on big CSVs. This is measured on the Pi before the checking day. If it is too slow, a table loads after its file's text, so search is never held back.
- SQL from the model is a new input to the server. It is contained by the read-only open, the authorizer, the scope check, and the time limit, and each has a test.

## Verification plan

1. Tests on fakes: types, names, the scope check refusing another agent's table, writes refused, multiple statements refused, the time limit, and the row limit.
2. Time the table load on the Mac, then on the Pi, for the 20,000 row CSV and a 200 MB CSV made by the corpus generator.
3. A live rerun of the CSV, xlsx, compute, and multi-document questions (about 25 questions, under $0.02), compared with the Dec 2 rerun.

## As built (Dec 2, 2026)

- `servers/doc_tables.py` holds the loader, the catalog, and `query`. `servers/documents.py` returns each unit's tables, and the fast pass writes them in the same step as the chunks.
- The authorizer allows a name from `WITH` only when no stored table has that name, so a CTE cannot borrow the name of another agent's table to read it. A CTE that shadows such a name reads only its own rows. Recursive CTEs are allowed and stopped by the time limit.
- A refused table says "that table is not in this agent's tables; call list_tables", so the model can recover.
- **Large CSVs (Dec 2).**
  - **Streaming.** A CSV over 1 MB (`ME3_LARGE_CSV_MB` changes it) is streamed into its SQL table row by row, so memory stays flat. Its column types come from the first 2,000 rows, and a typed column keeps a stray word as text, not as a lost row.
  - **Search.** Only those 2,000 rows are searchable, plus a line saying how many rows the table has and that `query_table` answers counts, sums, and lookups over all of them.
  - **Measured on the 1 GB test corpus:** 73 s and a 372 MB index, against 194 s and 3.15 GB with every row searchable. The 2.7 million row table loads complete.
  - **Why 1 MB:** it moves the practice corpus's own 1.2 MB shipments table to the sample path too, so its lookup question now has to go through SQL. The Dec 2 rerun checks that.
- Live, Dec 2, with the `me4` agent: CSV sums 10 of 10 (3 of 10 before), xlsx 4 of 4, compute 2 of 2, each citing its file and sheet.
- On the practice corpus, the March delayed count for Iloilo returned 52 and the Q3 revenue sum 180,964,000, both right.

## Sources

- SQLite authorizer and read-only open, Python `sqlite3` (`set_authorizer`, `set_progress_handler`, URI `mode=ro`): https://docs.python.org/3/library/sqlite3.html
- SQLite `query_only` pragma: https://www.sqlite.org/pragma.html#pragma_query_only
- Baseline misses: `bench/me4_eval.py` run of Nov 25, 2026, 9 of 15 on `csv_agg`, `csv_lookup`, and `xlsx_agg`.
