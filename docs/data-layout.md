# The data folder

`data/` holds everything the agent keeps between runs. It is not in git (it has the cost ledger, documents, and workspace files), so each machine, the Mac and the Pi, has its own copy. Code finds it through `ME3_DATA_DIR`, which defaults to `data/` in the repo, so setting it to `data/me4_eval` or `data/me4_demo_eval` points a whole run at another copy.

Each folder of `data/` has a `README.txt` saying what it is for, except `documents/` and `workspace/`: an agent would index or list a README there as a document or a project. This page is the committed copy of that map. The layout was tidied on Dec 4, 2026, for the ME4 demo (ADR-058); nothing was deleted, and old material moved to `archive/`.

## Folders

| Folder | What it is for | Read or written by |
|---|---|---|
| `documents/` | What document agents may read, one folder per agent scope: `customers`, `company_policy`, `contract_law`, `it_policy`, `workouts`, and `me4` (the ME4 demo files). Read-only to agents. | docs server, `servers.doc_index`, the workspace server (read-only) |
| `workspace/` | Where agents write files and build pages, with `.versions` (replaced files, ADR-028) and `.services` (server logs, ADR-057). Empty before the demo. | workspace server |
| `me4_demo_source/` | The ME4 demo files exactly as given: `me4.zip` and the unzipped `me4/`. Never edited; `documents/me4` is unpacked from the zip. | you, by hand |
| `me4_demo_eval/` | A separate copy of the demo files, its own index and workspace, and eval runs (`runs/`), for the demo question set. | `bench.me4_eval --eval-dir data/me4_demo_eval` |
| `me4_eval/` | The ME4 practice corpus (fictional), its gold questions, eval runs, and its own workspace with earlier runs in `workspace_archive/`. | `bench.me4_eval`, `bench.retrieval_bench`, `bench.me4_corpus` |
| `xlsx_recalc/` | Recalculated copies of workbooks whose formulas had no saved values, named `<content hash>-<day>.xlsx`, each with a `<content hash>.json` note of the original's size. The Pi sandbox mounts a copy over its original for `bash` and `serve`. A cache: safe to delete, then index again. | `servers/xlsx_recalc.py` at ingest (ADR-058) |
| `latency_bench/` | Synthetic clips and state for the latency bench. No recordings of people. | `bench.latency_bench` (ADR-036) |
| `agents/` | `active.json` (the agent picked on the face, the model per agent) and builder-made agents. | `harness/agents.py`, the face (ADR-039, ADR-040) |
| `archive/` | Old material kept for reference, never read by an agent: the practice copy that sat in `documents/me4`, the 1 GB ingest stress corpus, earlier workspaces, owner-name TTS probe clips, and folders moved aside by `doc_index --replace`. | nothing; see its README |

## Files

| File | What it holds | Written by |
|---|---|---|
| `docs_index.db`, `doc_tables.db` | Full-text index of every document, and its tables for `query_table` | `servers/doc_index.py` (ADR-052, ADR-053) |
| `vision_cache.db` | Pages read by the vision stage, kept apart so a rebuild never pays twice | `servers/vision.py` |
| `ingest_progress.json`, `docs_ingest.lock` | Ingest status for the face, and the writer lock | `servers/doc_index.py` |
| `cost_ledger.jsonl` | Every paid call, against the daily caps | `bench/cost_ledger.py` |
| `tool_calls.jsonl` | Every tool call the task servers ran | task servers |
| `clock.json`, `notes.db`, `lights.json`, `thermostat.json`, `music.json`, `delegate.json` | State of those task servers | each server |
| `outbox.json`, `contacts.yaml`, `published_sites.json`, `services.json`, `workspace_mock.jsonl` | Mock messages sent, phone bridge contacts, published sites, background services, what the mock `bash` would have run | comms, pages, workspace servers |

Logs are in `logs/` beside `data/`, one folder per run (`bench.run_report`).

## Getting the demo files ready (Mac or Pi)

```bash
uv run python -m servers.doc_index --zip data/me4_demo_source/me4.zip --name me4 --replace
```

This moves any old `documents/me4` to `archive/`, unpacks the zip, recalculates the two workbooks with LibreOffice, and indexes the six files. Run it again on the demo morning, so the 7-Eleven expiry figures (which use TODAY()) match that day. `--rebuild` instead empties the whole index and reindexes every folder.
