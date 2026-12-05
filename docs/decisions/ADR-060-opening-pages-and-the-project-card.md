# ADR-060: Opening pages without a false failure, a project card read from disk, and Pi logs on the Mac

Status: accepted. Quiel approved items 1, 2 and 4 of the Dec 5 review ("Yes, start 1, 2, 4"). Built and tested on fakes and the face demo. Not yet run on the Pi.

## Context

After the Dec 4 evening Pi session, Quiel reported two problems. The Pi was then turned off, so that run's log could not be read; the causes below come from the code and can be confirmed from the log once the Pi is back on.

- **"It said it didn't open in the browser even though it did."** Two paths in `servers/tasks/workspace/server.py` can do this:
  - **The GitHub Pages wait.** `open_published_site` waits for the page with six tries of up to 3 s each, plus 3 s pauses, and no deadline: up to about 33 s, then up to 8 s for the opener. The policy gives the tool 30 s. When the wait runs long, as it does for a site published a moment before, the harness reports a timeout and the agent says it failed. The server carries on and opens the page anyway.
  - **The opener.** `_open` ran `xdg-open` and waited for it to exit, with an 8 s limit. `xdg-open` can stay open as long as the browser it started, so an open page was reported as "the browser could not be opened".
- **The project card showed different things at different times.** It was built from `write_file` and `edit_file` calls seen in the current session (ADR-051). A session that reopened an old project, such as "publish the dashboard we made earlier", showed only the folder and the link. Files written by `export_table` (ADR-059), page checks, opens and running services never showed.
- **Reviewing a run needs the Pi on.** Event logs stay on the Pi's SD card, so a run cannot be read once the Pi is off.

## Decision

1. **Opening.**
   - `_site_is_up` works to one deadline, `SITE_UP_BUDGET_S` (18 s), and no request outlasts it. With the opener's 2 s, it ends well under the policy's 30 s. A site not up by then gets "still building, try again in a minute", and nothing opens late.
   - `_open` starts the opener in its own session and waits `OPENER_WAIT_S` (2 s). An exit code above zero is an error. An opener still running, or one that exits 0, counts as opened.
2. **The project card reads the project folder** (`project_summary` in `harness/ui.py`).
   - **When it updates:** whenever a tool touches a project (a write, `export_table`, `check_page`, `open_in_browser`, `publish_site`, or `serve` with a command naming a workspace folder). Then it lists the folder on disk.
   - **What it shows:**
     - the page's title, or the folder name;
     - the file count;
     - the main files, `index.html` first;
     - when it last changed;
     - one state at a time: Building, Fixing problems, Checked, Open, Running, Published, Publish failed, Publishing is off;
     - where to see it: the public link in large type, else the running service's address, else "Open on this screen".
   - **What it leaves out:** hidden files and `.versions`.
   - **When the folder is not on disk,** as in the face demo, it falls back to the file names seen in the events.
   - **Cost on the Pi:** the folder is listed only on those events, at most 500 entries, and the page still redraws the card only when its data changes.
3. **`bench.pi_logs`** copies the Pi's `events-*.jsonl` into the Mac's `logs/` with `rsync` over ssh. It copies new and grown files only and deletes nothing on either side. It brings over no audio. `logs/` is ignored by git. `--report` prints the newest copied run, and `bench.run_report <run id>` reads any of them. When the Pi is off it says so plainly.

## Alternatives

- **Raise the policy timeout to 60 s.** A user would wait a minute in silence for a site that is still building. A short deadline and "try again in a minute" is clearer.
- **Keep the card in the session only, and add more tools to it.** A project reopened in a new session would still show nothing until a file is written.
- **Copy logs from the Pi when the bot exits.** That needs the Mac reachable from the Pi at that moment, and a key on the Pi for the Mac. Pulling from the Mac uses the ssh login that already exists.

## Consequences

- A page opened by a slow `xdg-open` is reported as opened. If the opener fails after 2 s, the failure goes unseen. The page then simply does not appear, and the user can ask again.
- A first publish usually needs "open it" again after a minute, since GitHub Pages takes about that long to build a new site.
- The card can show a project the agent only read about, if it called `check_page` on it. That is still the project in front of the user.
- Pi runs read on the Mac show in `run_report --list` beside Mac runs. The run id says when it ran, not where.
- Not done in this step: the build-quality items of the review (a design brief, a page kit, a design check, a build eval, and background builds on a stronger model).

## Sources

- `xdg-open` manual: https://portland.freedesktop.org/doc/xdg-open.html. That it can stay open while the browser runs is from how its generic fallback starts the handler, and has not been checked on this Pi; the Dec 4 log will show which path it was.
- `rsync --itemize-changes` output format: https://download.samba.org/pub/rsync/rsync.1 (macOS ships rsync 2.6.9, checked on this Mac on Dec 5, 2026: `>f+++++++` for a new file).

## The Pi log (run `20261205-000204-86966a`)

With the Pi on again, `bench.pi_logs` copied the run. Every `open_published_site` there committed with `"opened": true` in under a second, so neither cause above was at work. The agent still said once "the browser didn't open. The result says it still needs your confirmation".

A fake run that printed the model's context showed why. The tool message was rewritten correctly, but a short yes (up to `answer_max_words`) is dropped before the LLM, so the model saw its own read-back question with no answer, then the automatic note. The Dec 4 "it needed confirmation" after a failed publish (ADR-059) fits the same cause.

Change, approved by Quiel ("Yes, make it"): `ToolPolicy._confirm` adds the short yes to the context as a user message right after the question, once the tool message is there, so the model reads question, yes, result. A longer yes already reaches the LLM as a transcript and is not added twice. Anthropic's adapter merges it with the note that follows into one user message.

Also seen in that run, not changed: "Yes. And then open it after." during the publish's undo window made the model call `publish_site` again (a second hold that timed out) and never open the site.
