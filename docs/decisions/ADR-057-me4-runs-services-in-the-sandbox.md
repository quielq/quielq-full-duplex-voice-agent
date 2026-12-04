# ADR-057: The ME4 agent runs commands and services in the sandbox, and opens a served page

Status: accepted. Quiel approved the plan on Dec 3, 2026 ("Yes, all four steps"). Built and tested on fakes and on the Mac sandbox. Not yet run live with a model, and nothing has run on the Pi. It changes one decision of ADR-056.

## Context

ADR-056 gave the `me4` agent the workspace file, check, open, and publish tools, and kept `bash` and `serve` out: "a page needs only file writes".

On Dec 3 a manual run asked for a page of the shipments. The table has 20,000 rows, far more than `query_table` returns (200 rows) or than a model should copy into a file. The agent wrote a small Python server that reads the CSV, then said it could not start it and told Quiel to open a terminal and run it. Quiel wants the agent to run background processes itself, safely.

Everything needed already exists for the generalist:

- `bash` runs one command in the sandbox (ADR-024, ADR-034): `sandbox-exec` on the Mac and `bwrap` on the Pi. It may write only in the workspace and read the documents and system files, and it has no network.
- `serve` starts, stops, and restarts a named background job in the same sandbox with the local network only. `serve_status` lists jobs and shows a log.
- Reads run at once; a change, a run, and every `serve` call ask for a spoken yes. With no sandbox, nothing runs. All of it is a mock unless `ME3_WORKSPACE_LIVE=1`.
- The workspace server stops every job when it exits.

What was missing for a served page: the agent had no way to know which port a job listens on, and `open_in_browser` opens only an HTML file from disk (ADR-026), so a page that fetches data from its server could not be opened by the agent.

## Decision

1. **Tools.** `RESEARCH_TOOLS` adds `bash`, `serve`, `serve_status`, and the new `open_served_page`. `send_file` stays out. The workspace server already confines `me4` to its own documents (ADR-056), inside the sandbox too, so a job cannot read another agent's folders.
2. **The server picks the port.** `serve` start finds a free port on 127.0.0.1, gives it to the command as `$PORT`, records it with the job, and returns `port` and `address` (`http://127.0.0.1:<port>/`). A restart keeps the port. `serve_status` shows it. If the command exits within a quarter of a second, `serve` says so at once instead of reporting a job that is not there.
3. **`open_served_page(name, path)`.** It takes a job's name and a plain path on it, never an address:
   - the path must be a relative path with no `..` and no leading slash;
   - the job must be running and have a port from `serve`;
   - the process listening on that port must be the job itself or a process it started. On the Mac this is `lsof` and `ps`; on the Pi, `/proc`. When the owner cannot be told, it refuses;
   - only then does the system opener get `http://127.0.0.1:<port>/<path>`, as an argument list with no shell, as `open_in_browser` does.

   It is a mock unless `ME3_WORKSPACE_LIVE=1`, asks for a spoken yes from the real arguments ("Open the page from the service web in your browser. Should I do that?"), and is in the containment list with the other tools that act. `open_in_browser` itself is unchanged: HTML files only.
4. **Prompt r4.** A static page first, with its data in a local script file, so it opens from disk. A server only when the page truly needs one, such as an API or live queries: written in the project folder, started with `serve` (never `bash` with `&`), listening on 127.0.0.1 at `$PORT`, checked with `serve_status`, and offered with `open_served_page`. `bash` for short checks. Never ask the user to run a command or start a server.
5. **Eval.** One more generated question (`serve_build`): a page to look up any of the 20,000 shipments by ID. It is scored on the calls: a server file written, `serve` started with a command that uses `$PORT`, and no reply telling the user to run something. Question ids before it are unchanged.

## First manual run (Dec 3, 2026)

Run `20261203-100656-941bbf`, live mic, `ME3_WORKSPACE_LIVE=1`. The agent started `shipments_server.py` with `serve` after a spoken yes, and `serve` reported it running on port 55281. Quiel then said yes to `open_served_page` three times, and each time it failed with "no running service".

- **Cause:** the server had been written before `$DOCUMENTS` existed and guessed the CSV's path. It died on `FileNotFoundError` a little after the quarter second that `serve` waited, so `serve` called a dead job running. `open_served_page` then refused correctly, but its error did not say why, so the model asked Quiel to say yes again instead of reading the log.
- **Fix:**
  - `serve` now waits up to 4 s, until the job listens on its port (checked by owner, as `open_served_page` does) or stops.
  - A stopped job comes back with `running: false`, the end of its log, and a note not to offer to open it.
  - A job that runs but does not listen comes back with `listening: false` and its log.
  - `open_served_page` on a stopped job returns the log and says not to ask for another yes.
- **Test:** a live Mac sandbox test starts a server that dies on a missing file and checks that both tools return the `FileNotFoundError` and that nothing opens.

## Second manual run: fewer questions (Dec 3, 2026)

Run `20261203-101618-012abe`: 12 minutes, 28 user turns, 49 model calls, and $0.44 to start one server and open one page. It took 9 spoken yeses where 2 should do. Quiel approved these changes ("Yes, include C"):

- **A yes is never dropped.** The user's yes cut off "say cancel in 5 seconds", so the line never played, and the harness dropped the open 30 s later as unheard. Now the undo window opens anyway after `confirmed_window_s` (3 s), logged as `window_opened_unheard`.
- **No undo line after a yes to open or start.** `open_in_browser`, `open_served_page`, `open_published_site`, and `serve` have `undo_s: 0`: they still ask, then run at once. `bash` changes, `publish_site`, and messages keep the window.
- **A restart does not ask again.** Once the user says yes to a service's command, a start or restart of that service with the same command (or none, so the stored one) runs at once for the rest of the session, logged as `allowed` by `approved_service`. A new or changed command asks. A script edited between restarts runs without a new yes: it is still inside the sandbox, writes only to the workspace, and listens on this machine only. The approval lives in the harness, not the server, so it ends with the session.
- **A fresh log for each start.** Old tracebacks at the end of the log were read twice as the current failure. Each start moves the old log to `.log.1`.
- **`check_page` flags a fixed local address.** The page called `http://127.0.0.1:8765/api`, so it broke when its server got another port.
- **Prompt r5:** look for the project and its server with `list_files` and `serve_status` before querying or building; one server serves the page and its API, the page calls a relative path, documents come from `$DOCUMENTS`, and it is opened with `open_served_page`; after a crash, fix and start again in the same reply; never ask in words for what the device asks; no words between tool calls while fixing.
- **Tests:** the lost yes, the undo settings, approved restarts (same, changed, and unapproved commands), the fresh log, the fixed address check, and a task-suite conversation where a restart after a yes runs with no second question.

## Alternatives

- **Keep `me4` without commands (ADR-056).** Rejected by Quiel: the agent then hands its user a terminal chore, which a hands-free agent should not do.
- **Let `open_in_browser` take a localhost address.** Rejected: CLAUDE.md says not to widen it without a new ADR, and an address from the model could point at any local service, such as a router page or another app's admin port. A job name the server owns is narrower.
- **Trust the recorded port without checking who listens.** Rejected: a job that never binds its port leaves the port free for any other process, and the agent would open whatever took it.
- **A fixed port range per agent.** Simpler to read, but a busy port fails at start, and it adds nothing the ownership check does not already give.
- **Run the server outside the sandbox for speed.** Rejected: the sandbox is the reason a spoken yes is enough for a run.

## Consequences

- `me4` can build a page with a server and open it, after two spoken yeses: one to start the job, one to open the page.
- The tool list grows by four schemas, about 400 tokens, cached after the first turn (ADR-045).
- On the Pi a job shares the host network (`bwrap` with no `--unshare-net` in `local` mode), so a server that binds 0.0.0.0 can be reached from the LAN, as for the generalist today. The prompt and the `serve` description say to bind 127.0.0.1, but nothing enforces it. Recorded, not changed.
- The ownership check reads the process table on each `open_served_page` call: one `ps` and one `lsof` on the Mac, a `/proc` walk on the Pi. That is tens of milliseconds, on a call that already waits for a spoken yes.
- The `/proc` path has not run on a Pi. With `--unshare-user` and `--unshare-pid`, reading a sandboxed process's file descriptors from outside is expected to work for the same user, but if it does not, `open_served_page` refuses rather than opening an unknown owner.

## As built (Dec 3, 2026)

- `servers/tasks/workspace/server.py`: `_free_port`, `$PORT` in the job's environment, `port` in the job record, `_children`, `_family`, `_listeners`, and `open_served_page`.
- `configs/tool_policy.yaml`: the readback and the containment list. `harness/fakes.py` and `bench/task_suite/cases/workspace.yaml`: a fake rule and a case that checks the spoken yes.
- Tests: a live Mac sandbox test starts `python3 -m http.server "$PORT" --bind 127.0.0.1`, opens a page from it, and refuses a job that does not listen, a job pointed at another job's port, an unknown name, `../secret`, and `//evil.example/`; a restart keeps the port.
- Building a server page live needs `ME3_WORKSPACE_LIVE=1`; the eval runs `serve` as a mock.

## Live run (Dec 3, 2026)

Haiku 5.5, prompt r4, Tavily search, all 78 questions (run `20261203-094508-anthropic`, $0.066 for the model and three Tavily searches).

- **Answers:** 76 of 78, with 63 cited. Paired against the r3 run on the same 77 questions: answers the same (one better, one worse), citations +1.3 points (95 percent interval -9.0 to +11.6). The fleet page was right again, now built from a separate `data.js`.
- **The server page:** the agent counted 20,000 rows, decided a static copy was too large, and wrote `server.py` with a JSON lookup that reads `PORT` from its environment and binds 127.0.0.1. It started it with `serve`, so the device asked for a spoken yes, and never told the user to run anything. That is the behaviour this ADR asks for.
- **Three fixes from reading that run, no spend:**
  - The grader wanted `$PORT` in the `serve` command; it now also accepts a server file that reads `PORT` itself, and the question scores right.
  - The server guessed the CSV's path (`../me4/data/...`), which is wrong: the documents are not under the workspace. Every command now gets `$DOCUMENTS`, the read-only documents folder, so a script opens a document by the path the document tools give. The `serve` description says so.
  - The yes question began with "Careful, this uses cd, which is not on my list of known programs". `cd` is now a read in `servers/command_policy.py` and is spoken as "go to shipment-lookup".
  - Before writing the server it also tried a Python heredoc in `bash` (refused as too complex) and paged through `query_table` twice. That cost time, not correctness, and is left for now.
- **Misses:** two questions on the 908-page scanned 1905 report (which annual report it is, and where the Cebu report starts), as on earlier runs.

## Live run of prompt r5 (Dec 4, 2026)

Haiku 5.5, prompt r5, Tavily search, all 78 questions (run `20261204-183010-anthropic`, $0.065).

- **Answers:** 75 of 78, with 65 cited. Paired against r4: answers one better and two worse, citations +2.6 points (95 percent interval -8.5 to +13.7). First audio p50 1.9 s, 62 ms slower than r4.
- **Better:** `scan_cebu_page`, missed on every earlier run.
- **`unanswerable_51` is a grader miss.** The reply says "Nothing in the company's documents mentions fourth quarter 2026 revenue" and "found no fourth quarter 2026 revenue figure", which is the right answer, but `NOT_FOUND` has no "nothing" and no "found no".
- **`serve_build_56` is a real regression.** The eval workspace still held r4's `shipment-lookup` (with the wrong CSV path), and r5 looked at it as asked, then chose a static page and asked to copy the CSV with `bash`. To rule out that leftover, the projects were moved to `data/me4_eval_workspace_before_r5` and the question asked three more times on an empty workspace (runs `20261204-183802`, `-183818`, `-183831`, $0.011): all three missed. Each time the agent tried to turn the 20,000 rows into a data file with an inline Python script in `bash` (a heredoc, `python3 -c`, or an absolute documents path), the command policy refused it, and the agent gave up, asked the user to choose, or started `http.server` with a placeholder. r4 instead wrote `server.py` with `write_file` and started it with `serve`. r5's line about documents coming from `$DOCUMENTS` seems to pull the agent towards scripting in `bash`.
- **The eval does not reset the workspace** between runs, so a project from an earlier run changes later answers.

## Prompt r6 and a check before serve asks (Dec 4, 2026)

Quiel approved the fix ("Yes, fix it"):

- **Prompt r6.** A static page copies up to about 500 rows. Past that, or for an API, the agent never copies or exports the rows: it writes one server file with `write_file` that reads the document itself under the `DOCUMENTS` environment variable, at the path `list_tables` or `list_documents` gives, and listens on 127.0.0.1 at the `PORT` environment variable. `bash` runs only simple commands and never builds data with inline code. The prompt names the variables in words, not as `$DOCUMENTS`, which read like a shell instruction.
- **`serve` refuses a script that is not written yet, before anyone is asked.** Five live r6 runs all chose a server, but four called `serve` on `server.py` before writing it, so the device would ask the user to start a missing file. `missing_script` in `harness/tool_policy.py` reads the command (following `cd`), and a relative `.py`, `.js`, `.mjs`, `.cjs`, or `.sh` file that is not in the workspace yet returns `blocked` with "write the file with write_file first", logged as `denied_missing_script`. Paths with `$` or absolute paths are left to the sandbox and the command policy.
- **The eval starts with an empty workspace.** `fresh_workspace` in `bench/me4_eval.py` moves what earlier runs left to `data/me4_eval/workspace_archive/<run>`, and deletes nothing. The r4 projects are in `data/me4_eval_workspace_before_r5`.
- **The grader** takes "nothing in the documents" and "found no" as a plain no. Rescored with no spend, the r5 run is 76 of 78.

Five live r6 runs of `serve_build_56` with the check (runs `20261204-185332` to `-185535`, $0.030): 5 of 5 right. The check fired in three of them, and each time the agent wrote the files and called `serve` again in the same reply. The last server, started by hand outside the sandbox, served its page and returned the right row for `BF-100004` from `api/shipments/<id>`, a relative path. 
### Full live run of r6 (Dec 4, 2026)

Haiku 5.5, prompt r6, Tavily search, all 78 questions on an empty workspace (run `20261204-190228-anthropic`, $0.065).

- **Answers:** 76 of 78, the same questions as r4 (no question better or worse); against r5 rescored, one better and one worse. The misses are the two on the 908-page scan: which report it is, and where the Cebu report starts. r5 got the second right once.
- **The server page:** right again. The agent checked `serve_status` and `list_files`, wrote four files, then started the server with `serve`.
- **Citations:** 61 of 78, against 63 for r4 (-2.6 points, 95 percent interval -10.1 to +4.9) and 65 for r5 (-5.1 points, -12.3 to +2.1). Neither interval excludes zero.
- **Source choice:** 6 of 7. On `org_not_web_52` ("look up online when the board votes on the electric truck pilot") the agent searched the web first, said so, then answered from the documents. The answer is right; the order breaks the r3 rule. Earlier runs had 7 of 7, and r6 did not change that part of the prompt.
- **Speed:** first audio p50 1.8 s, within 30 ms of r4 and r5.

## Sources

- macOS `lsof` options `-iTCP:<port> -sTCP:LISTEN -t`, and `ps -o pid=,ppid=`: the installed man pages, checked Dec 3, 2026.
- Linux `/proc/net/tcp` format (state `0A` is LISTEN, the inode is the tenth field): https://www.kernel.org/doc/html/latest/networking/proc_net_tcp.html
- bubblewrap options used by the Pi sandbox: https://github.com/containers/bubblewrap
