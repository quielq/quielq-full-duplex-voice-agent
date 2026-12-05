# ADR-063: Prerequisite chains and no going back

Date: Dec 5, 2026

## Context

Run 20261205-123012-80e004 (Pi, me4 agent, Haiku 5.5) answered "if a student fails AI 202, which
third-year first-semester courses can they not take" wrongly. It read one curriculum page and the
flowchart and named AI 303 and AI 307. The answer should be AI 301, AI 302, and AI 303: AI 301 and
AI 302 need AI 203, and AI 203 needs AI 202. On later turns it kept going back to correct the earlier
answer after the user had moved on, and a bare "Stop." made it correct itself once more.

## Decision

Prompt only, no harness change on the demo morning.

- Research prompt r11: for rule questions, read the rules table page by page with read_document,
  starting at the page that lists the course named and reading each page up to the year asked. Then
  work silently: find every course that needs the course named, then every course that needs one of
  those, until none are left. Any course found is blocked, even if it was never failed. Only then
  keep the year and semester asked, by the heading above each course.
- Research r11 and VIA v8: answer only the latest request. Never go back to correct, finish, or add
  to an earlier answer unless the user asks about it. A bare stop or cancel gets "Okay" and nothing
  more.

## Alternatives

- A tool that computes the prerequisite closure from the table. That would make the answer
  deterministic, but it is new code on the demo morning and it is specific to one document.
- A larger model for the me4 agent. Slower and more expensive on every question.
- Holding back every reply but the last in a turn (harness code). It is already partly done by quiet
  work (ADR-062), and it is too late to widen it.

## Consequences

Live check on the Mac, Haiku 5.5, through the ledger, about $0.044 in total:

- First r11 wording (logic and uni_curriculum kinds, three runs each): every other question was
  right in all three runs. The AI 202 question was right once in three. The two misses never read
  page 4.
- Second wording (which pages to read, work silently), AI 202 question three more times: right once
  in three. One miss read pages 6 and 5 only. The other read pages 6, 4, and 5 and still missed the
  link through AI 203. The model still sometimes thinks aloud ("No, AI 304 needs AI 204").

So the prompt does not make this question reliable on Haiku. Treat it as a known weak spot in the
demo. The no-going-back rule is untested live, because each eval question starts a fresh session.
