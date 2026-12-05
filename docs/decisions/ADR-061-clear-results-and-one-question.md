# ADR-061: Clear results, one question, and a quieter build

Status: accepted. Quiel approved items A to E of the Dec 5 review ("Yes, do A to E"), and asked that opening a project show its card. Built and tested on fakes. The live check (E) is below.

## Context

Run `20261205-090824-e7c6c8` on the Pi (me4 agent, prompt r8, 22 turns, $0.40), with the yes fix from ADR-060 in place:

- Both browser opens ran within half a second of the yes, and all three publishes went out (commits `ae6de32`, `6b96b9d`, `bc6d05a`). Each time the model said the tool still needed a confirmation, once as "That's not accurate: the last open request came back as needs confirmation". Quiel said yes eight times for three actions.
- On fakes, the voice path rewrites the tool message and puts the yes after the question every time. The live difference was not found: the Pi does not record what the model is sent.
- The model asked "Should I open it in the browser?", and after the yes the harness asked again. The research prompt said both "never ask in words first" and "offer to open it with open_in_browser".
- A publish said "Say cancel in the next 5 seconds to stop it" after the spoken yes, a second question, then about 20 s of silence while GitHub took the files.
- "Open the dashboard project" read `server.py` and asked to start the server. The project card appeared only once the open was asked.
- The category build took 88 s and spoke seven "I'll check..." lines.

## Decision

A. **The note carries the result, and the log shows what the model was sent.**
   - `RESULT_NOTE` says it is the latest status of the tool and replaces any earlier one, including `needs_confirmation`. It adds `The result: ...` from four fields the tool's own server sets (`url`, `opened`, `published`, `path`), and only when the value is a plain path or address (letters, digits, `. / : # ~ + - _`). This is a narrow exception to ADR-023: no file, page, or command text reaches the user role. A failed or mock note carries no fields.
   - `ContextWindow` logs `llm_context` for every request: whether it is speculative, how many messages, and the last six as short lines (a tool message as its status). A write-back that finds no tool message logs `write_back_missed`. The next live run shows the cause instead of leaving it to a guess. Logs stay out of git.

B. **One question per action.** r9 and VIA v6 drop the offer to open or publish after a build, and say that the device's question is the only one, so a request to open or publish calls the tool in that reply. Both say to trust the note over an earlier `needs_confirmation`.

C. **Publishing after the yes.** `publish_site` gets `undo_s: 0`. The spoken read-back already names the folder, the site, and that anyone can see it, and the yes to it is the approval, as for `open_in_browser` and `serve` (ADR-057). A new rule key, `said`, replaces the shared phrase after the yes: "Okay, publishing now. It takes about twenty seconds." The readback stays, as ADR-024 requires for an open-world destructive tool.

D. **Working like a developer tool** (r9).
   - "Open the project" calls `open_in_browser` on its `index.html` at once, or `open_published_site` when the user says the web.
   - A build has two spoken sentences: one before the first tool, one at the end with what changed and that the check passed.
   - A question about a built page is answered from its own files with `read_file`.

   The project card follows a `read_file` in a workspace project and an open by name (`open_published_site`, `open_served_page`), not only builds. A card opened that way starts as "Ready", not "Building", and shows the link this device last published that folder under (`data/published_sites.json`, when the site has the folder's name).

E. **A live scripted check on the Mac** before the Pi, recorded below.

## Alternatives

- **Find the live cause first.** The fake voice path is correct and the Pi keeps no context log, so A makes the model's view right whatever the cause, and `llm_context` finds the cause on the next run.
- **Keep the 5 s window for publishing and say "publishing in five seconds".** It is still a second step after an explicit yes, and the demo needs one question per action. Cancelling a publish after the yes is still possible by publishing again or deleting the folder from the repo.
- **Drop the read-back and keep only the model's question.** The harness could not check what the model asked (ADR-024).

## Consequences

- The note for a publish or an open names the link or file, so the reply can say it even if the tool message is stale.
- A publish runs as soon as the yes is heard. There is no spoken undo.
- `llm_context` adds one line per model request to the event log.
- Prompts r9 and v6 have not run on the Pi.

## Sources

- Run `20261205-090824-e7c6c8`, Pi, Dec 5, 2026 (event log copied with `bench.pi_logs`, not in git).
- Pipecat 1.13.0, `processors/aggregators/llm_response_universal.py`: `_run_speculative_inference` sends a provisional copy of the context; `_handle_function_call_result` calls `on_context_updated`. Read from the installed package.

## Live check (E), Dec 5, 2026

Two scripted voice sessions on the Mac: the me4 agent on Haiku 5.5, scripted speech-to-text, fake speech output, a real `open_in_browser` (`ME3_WORKSPACE_LIVE=1`), and `publish_site` as a mock. $0.0035 in all, through the ledger. Runs `20261205-093131-98bff1` and `20261205-093254-251836`.

- "Open the dash project": one question (the read-back), then "The dash project is open in your browser now." `llm_context` showed the model the rewritten result, the yes, and the note.
- "How many rows does the page show": it read `app.js` and `data.js` and answered 14, which is right.
- "Publish it on the web": one question, no undo window, and "Publishing is switched off here, so nothing went online" for the mock.
- Left as is: before opening, the first run checked the server and the second listed the files, each with one spoken sentence. After the r9 open rule was tightened, it no longer checks the server. A real publish and the Pi have not run with these changes.
