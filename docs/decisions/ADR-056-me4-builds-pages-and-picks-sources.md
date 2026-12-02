# ADR-056: The ME4 agent builds pages and picks its source by what a fact is about

Status: accepted. Quiel approved the plan on Dec 3, 2026. Built and tested on fakes. Not yet run live. It revisits one rejected alternative of ADR-055.

## Context

On Dec 3 a live mic run (`20261203-065712-81a59e`, the `me4` agent, prompt r2) was asked to "do a web search and make a web page based on this fleet register", meaning an inventory of the trucks with photos of each model, filters, and sorting. It answered that it could not build a web page or save files, and that it would not search the web because the fleet register is internal.

Both answers came from the design:

- ADR-055 gave the research agent the docs and knowledge servers only. It rejected the workspace "for now; revisit if ME4 requires publishing an answer".
- Prompt r2 said only when not to use the web ("never for facts about the organisation in the documents"). It never said that a public fact about something the documents name, such as a truck model, belongs to the web. The model read the request as a web search about the company.

Quiel wants the ME4 agent to do everything: answer from the documents without letting the web change them, use the web where the question needs the outside world, and build pages from both.

## Decision

### The research agent gets the build tools

`RESEARCH_TOOLS` in `harness/agents.py` is now the six document tools, the three web tools, and these workspace tools:

`list_files`, `read_file`, `write_file`, `edit_file`, `grep`, `check_page`, `open_in_browser`, `publish_site`, `open_published_site`.

It never gets `bash`, `serve`, `serve_status`, or `send_file`. A page needs only file writes, and plain JavaScript in the page covers filters and sorting. The bot starts the workspace server for a research agent, and the agent's tool list keeps the rest out of the schema. A tool outside the list stops at `deny_unknown`.

The tool policy is unchanged (ADR-011, ADR-024, ADR-026, ADR-049): `open_in_browser` and `publish_site` still ask for a spoken yes, and both are mocks unless `ME3_WORKSPACE_LIVE=1` and `ME3_TOOL_STAGES=pages=github`.

### The workspace server enforces the document scope

The workspace server reads `data/documents` too (`read_file`, `list_files`, `grep`). Without a change, `me4` could have read every other agent's documents through it. ADR-039 says the scope is enforced in the server, never only in the prompt, so:

- `scope()` moves from the docs server to `servers/common.py` as `doc_scope()`, shared by both servers.
- `task_clients` passes `ME3_DOC_SCOPE` to the workspace server as well as the docs server.
- The workspace server reads the workspace and only the scoped document folders. The sandboxed `bash` would also see only those, though a research agent cannot call it.

The generalist runs without a scope, so nothing changes for it.

### Prompt r3: which source for what

`RESEARCH_PROMPT_VERSION = "r3"`. The new rule picks the source by what the fact is about:

- **The organisation in the documents**, its people, records, figures, and plans: documents only. Never search the web for it. If the documents do not have it, say so.
- **The outside world**: current figures, public events, definitions, and public facts about things the documents name (a product, a vehicle model, a place, a law): the web, naming the site.
- **Both**: the organisation's part from the documents first, then the public part from the web, saying which came from where. A web page never changes a figure the documents give.

It adds the build steps from the generalist's `<building>` section, shortened: rows come from `query_table`, facts and their sources go to `notes.md`, `index.html` works by itself with the sources at the bottom, it is checked with `read_file`, and opening or publishing is offered, not done.

### `check_page`: a built page is checked, not read back

The generalist's build steps ended with "check the result with read_file", which asks the model to spot a broken link in up to 300 lines by eye. The workspace server gains `check_page`, read-only and closed world. It parses one HTML file in the workspace with the standard library's `HTMLParser` and lists, at most twelve at a time:

- tags left open and end tags that close nothing (leaving out the ones HTML closes itself, such as `<p>` and `<td>`);
- links, images, scripts, and styles that point to a workspace file that does not exist, or outside the workspace;
- scripts and styles loaded from another site (the page must work by itself);
- images without alt text, and a missing `<title>` or viewport tag.

It names the sites outside images come from, but does not count them as problems. Both prompts now say to call it, fix what it lists, and call it again before saying a page is done. The generalist's prompt is `v5` for this one change.

### Search returns image links on request

`search` gains `images` (default false). With Tavily it adds `include_images` and `include_image_descriptions` and sets `search_depth` to `basic`. Tavily's docs list one credit for a basic search and no charge for images, and `auto_parameters` could otherwise raise the depth to advanced at two credits. With DuckDuckGo it calls `DDGS().images`. Either way the tool returns at most six http(s) links, each with a description and, from DuckDuckGo, the page it is on. The fake returns one made-up link.

The prompt says to use only image links `search` returned, with alt text, and never to make one up. The page links to the images where they are hosted; nothing is downloaded into the workspace.

## Alternatives

- **Send build requests to the generalist.** It works today, but the generalist sees every sample document and has a long prompt about timers and lights (the reasons ADR-055 made `me4`). Rejected.
- **Give the research agent the whole workspace server, `bash` included.** `bash` adds command confirmations to a demo about questions, and a page needs no command. Rejected.
- **Keep r2 and add one sentence allowing web facts about named products.** It fixes the fleet case but leaves no rule for requests that need both sources. Rejected for the fuller rule.

## Consequences

- Every request carries more input. Measured Dec 3 by length (about four characters a token): the research agent's tool schemas grow from about 4,500 characters (1,100 tokens) to 8,300 (2,100 tokens), and the prompt from 1,744 to 3,245 characters (about 375 tokens more). Anthropic prompt caching is on (ADR-045), so after the first turn of a session these are read from the cache. First audio has not been measured live with them yet.
- r3 has not run live. The eval adds cases for each kind of source (`bench/me4_cases`), and a live comparison against r2 waits for Quiel's approval of the spend.
- A page with web images loads them from other sites when opened, and a published page shows them to anyone. The images belong to those sites: the page is for the demo, not for redistribution.

## Sources

- ADR-039, ADR-049, ADR-055 in this folder.
- Run `20261203-065712-81a59e` (local log, not in git).
- Tavily search parameters: https://docs.tavily.com/documentation/api-reference/endpoint/search (read Dec 3, 2026).
- Tavily credits: https://docs.tavily.com/documentation/api-credits (read Dec 3, 2026).
