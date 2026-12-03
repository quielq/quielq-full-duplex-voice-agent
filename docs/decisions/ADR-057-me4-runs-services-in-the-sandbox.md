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
- Prompt r4 has not run against a real model. Building a server page live also needs `ME3_WORKSPACE_LIVE=1`.

## Sources

- macOS `lsof` options `-iTCP:<port> -sTCP:LISTEN -t`, and `ps -o pid=,ppid=`: the installed man pages, checked Dec 3, 2026.
- Linux `/proc/net/tcp` format (state `0A` is LISTEN, the inode is the tenth field): https://www.kernel.org/doc/html/latest/networking/proc_net_tcp.html
- bubblewrap options used by the Pi sandbox: https://github.com/containers/bubblewrap
