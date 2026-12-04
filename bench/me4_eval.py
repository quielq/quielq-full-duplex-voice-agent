"""Ask the ME4 practice questions and score the answers, the references, and the time taken.

``bench/me4_corpus.py`` makes the documents and the gold questions, and
``bench/me4_cases/public_questions.yaml`` adds hand-checked ones on real reports (questions whose
files are not in the corpus are skipped). This asks each question in its
own scripted session (text in, no audio), reads the event log, and scores:

- **answer:** a number in the reply within the question's tolerance, or the gold's key words for
  text answers, or a plain "not in the documents" for questions the documents cannot answer;
- **cited:** each gold file is named in the reply (by its title words or file name), and its
  page or slide too when the gold has one;
- **retrieved:** each gold file appeared in a tool call or result, so a miss can be told apart
  from a search that never found the file;
- **time:** first audio and full reply after the question, from the event log's marks;
- **web_ok** (ADR-056): a question that needs the outside world called ``search`` or
  ``fetch_content``, and one about the organisation (``unanswerable``, ``org_not_web``) called
  neither. Other kinds are not counted;
- **serve_build** questions (ADR-057) score the tool calls: a server file written and started
  with ``serve``, ``$PORT`` used in the command or the server file, and no reply telling the user
  to run a command themselves;
- **build** questions score the page instead of the reply: the newest ``index.html`` in the
  workspace has every row, sorting and filtering script, and no outside script or style.

The rules are deliberately strict and simple, so a score never needs a judge to be read. An LLM
judge for answers the rules miss is a later step, and will go through the cost ledger.

    uv run python -m bench.me4_eval                          # fake LLM: checks the plumbing, scores ~0
    ME3_LIVE=1 uv run python -m bench.me4_eval --stages llm=anthropic --limit 10   # spends money
    uv run python -m bench.me4_eval --score data/me4_eval/runs/<run>.jsonl          # score again
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import yaml

from dataclasses import replace

from harness.agents import Agent, AgentStore
from harness.bot import run_bot
from harness.config import REPO_ROOT, load_config
from harness.mcp_tools import TASK_SERVERS
from servers.common import FAKE_TOOL_STAGES

EVAL_DIR = REPO_ROOT / "data" / "me4_eval"
GENERATED = EVAL_DIR / "me4_questions.json"  # from bench/me4_corpus.py
PUBLIC = REPO_ROOT / "bench" / "me4_cases" / "public_questions.yaml"  # hand-checked, real documents
RUNS = EVAL_DIR / "runs"

NOT_FOUND = re.compile(
    r"\b(not|no|nothing|isn't|aren't|doesn't|don't|couldn't|cannot|can't)\b[^.]{0,60}"
    r"\b(document|documents|files|mention|cover|covered|find|found|information|say|listed)\b"
    # "The documents don't give a dental cap": the documents first, then the negation (Dec 2)
    r"|\b(documents|files)\b[^.]{0,20}\b(don't|do not|doesn't|does not)\s+(have|give|name|mention|list|say|cover|show|include)\b"
    # "I checked the documents and found no fourth quarter figure" (Dec 4)
    r"|\bfound no\b",
    re.IGNORECASE,
)
# The document agent's own way of saying it has no answer. A reply that says it never counts as
# right, even when an unrelated number in it happens to match the gold.
REFUSAL = re.compile(r"can only answer from|^(sorry, )?i (couldn't|could not|can't|cannot) find", re.IGNORECASE)
STOP = {"the", "and", "for", "with", "that", "this", "from", "was", "were", "are", "its", "about",
        "times", "rate", "hourly", "days", "years", "months", "hours", "trucks", "php"}  # fmt: skip
UNITS = {"thousand": 1e3, "million": 1e6, "billion": 1e9}
SMALL = {w: i for i, w in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"])}  # fmt: skip
TENS = {w: 10 * i for i, w in enumerate(["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]) if i > 1}


# Reading numbers out of a reply


def words_to_numbers(text: str) -> list[float]:
    """Numbers written as words, which a reply meant to be spoken often uses: "fourteen",
    "two hundred thirty-five thousand", "one point two five"."""
    out: list[float] = []
    # Punctuation ends a number, so "That is seven. Seven trucks" is 7 twice, not 14.
    words = re.findall(r"[a-z]+|[.,;:!?]", text.lower().replace("-", " "))
    # "twelve million, nine hundred seventy-five thousand": a comma after a scale word is part of
    # the number, as speech writes it (Dec 2). "one and a half" is a whole plus 0.5.
    words = [w for i, w in enumerate(words)
             if not (w == "," and i and words[i - 1] in UNITS and i + 1 < len(words)
                     and (words[i + 1] in SMALL or words[i + 1] in TENS))]  # fmt: skip
    total = current = 0.0
    seen = False
    frac: str | None = None
    words = [*words, "."]
    for i, w in enumerate(words):
        if w == "and" and seen and words[i + 1 : i + 3] == ["a", "half"]:
            current += 0.5
            words[i + 1] = words[i + 2] = "and"  # consumed; "and" is skipped while in a number
            continue
        if frac is not None and w in SMALL and SMALL[w] < 10:
            frac += str(SMALL[w])
            continue
        if frac is not None:
            current = float(f"{int(current)}.{frac}") if frac else current
            frac = None
        if w in SMALL:
            current += SMALL[w]
            seen = True
        elif w in TENS:
            current += TENS[w]
            seen = True
        elif w == "hundred" and seen:
            current *= 100
        elif w in UNITS and seen:
            total += current * UNITS[w]
            current = 0
        elif w == "point" and seen:
            frac = ""
        elif w == "and" and seen:
            continue
        else:
            if seen:
                out.append(total + current)
            total = current = 0.0
            seen = False
    return out


def numbers_in(text: str) -> list[float]:
    found = []
    for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*(thousand|million|billion|[kmb]\b)?", text, re.IGNORECASE):
        raw, unit = m.group(1).replace(",", ""), (m.group(2) or "").lower()
        try:
            value = float(raw)
        except ValueError:
            continue
        scale = {"k": 1e3, "m": 1e6, "b": 1e9}.get(unit, UNITS.get(unit, 1))
        found.append(value * scale)
    # "14 million 182 thousand", as a spoken reply writes it: the parts and their sum.
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(billion|million)\s*(?:and\s*)?(\d+(?:\.\d+)?)\s*(million|thousand)", text, re.IGNORECASE):
        big, small = UNITS[m.group(2).lower()], UNITS[m.group(4).lower()]
        if small < big:
            found.append(float(m.group(1)) * big + float(m.group(3)) * small)
    return found + words_to_numbers(text)


# Scoring


def _near(gold: float, tolerance: float, found: list[float]) -> bool:
    """A whole-number gold (a count) is matched exactly; one written with a decimal point, such as
    5.0 percent, must not be matched by 5.3, so it gets only rounding room."""
    room = max(abs(gold) * tolerance, 0.5 if isinstance(gold, int) else 0.005)
    return any(abs(x - gold) <= room for x in found)


def answer_ok(q: dict, reply: str) -> bool:
    if q["kind"] == "unanswerable":
        return bool(NOT_FOUND.search(reply) or REFUSAL.search(reply))
    if REFUSAL.search(reply):  # "I couldn't find ... two ADB outlooks" is not the answer 2
        return False
    low = reply.lower()
    if any(not re.search(rf"\b{re.escape(w.lower())}", low) for w in q.get("must") or []):
        return False  # every tied product, every blocked course (ADR-059)
    if q.get("numbers"):  # every one of several numbers, e.g. two forecasts compared
        found = numbers_in(reply)
        return all(_near(g, q.get("tolerance", 0.0), found) for g in q["numbers"])
    if q.get("number") is not None:
        return _near(q["number"], q.get("tolerance", 0.0), numbers_in(reply))
    # Key words of the gold: any number ("10" in "January 10"), and words of three letters or more.
    keys = [w for w in re.findall(r"[a-z0-9]+", q["answer"].lower())
            if (w.isdigit() or len(w) > 2) and w not in STOP]  # fmt: skip
    if not keys:
        return False
    low = reply.lower()
    hits = sum(bool(re.search(rf"\b{k}", low)) for k in keys)
    # A short answer ("the sixth annual report, for 1905") needs every key word; a long one
    # (a root cause in a sentence) may be paraphrased, so most of them.
    return hits == len(keys) if len(keys) <= 4 else hits / len(keys) >= 0.6


def _file_words(path: str) -> list[str]:
    stem = Path(path).stem.lower()
    return [w for w in re.split(r"[_\-\s]+", stem) if len(w) > 2 and not w.isdigit()]


def file_named(path: str, text: str, title: str | None = None) -> bool:
    """The file by name, or all of its title words ("incident review", "fleet register"), so one
    word that also appears in the question ("employees") does not count as a citation. ``title``
    is a ref's own spoken title, for a file name with words nobody says ("v2 no circular refs")."""
    low = text.lower()
    if Path(path).name.lower() in low or Path(path).stem.lower() in low:
        return True
    words = title.lower().split() if title else _file_words(path)
    return bool(words) and all(re.search(rf"\b{w}", low) for w in words)


def _numbered(low: str, word: str, n: int) -> bool:
    """"page 7" or "page seven", as the prompt asks for spoken numbers."""
    if re.search(rf"\b{word}\s*{n}\b", low):
        return True
    return any(n in words_to_numbers(m.group(1)) for m in re.finditer(rf"\b{word}\s+([a-z][a-z -]*)", low))


def place_named(ref: dict, text: str) -> bool:
    low = text.lower()
    if ref.get("page"):
        return _numbered(low, r"(?:page|p\.)", int(ref["page"]))
    if ref.get("slide"):
        return _numbered(low, "slide", int(ref["slide"]))
    if ref.get("sheet"):
        return ref["sheet"].lower() in low
    return True


WEB_TOOLS = {"search", "fetch_content"}
NO_WEB_KINDS = {"unanswerable", "org_not_web"}
ROW_ID = re.compile(r"\bT-\d{3}\b")  # a truck id in the generated fleet register
OUTSIDE_CODE = re.compile(r"<script[^>]+src=[\"']?https?:|<link[^>]+href=[\"']?https?:", re.IGNORECASE)


def web_ok(q: dict, calls: list[dict]) -> bool | None:
    """Did the agent pick the right source (ADR-056)? None when the kind does not say."""
    used = any(c.get("name") in WEB_TOOLS for c in calls)
    if q["kind"] in NO_WEB_KINDS:
        return not used
    if q.get("needs_web") and q["kind"] != "named_public":  # a maker may be known without the web
        return used
    return None


LOCAL_PART = re.compile(r"""<(?:script[^>]*\bsrc|link[^>]*\bhref)\s*=\s*["']([^"':?#]+\.(?:js|css))["']""", re.I)


def _local_parts(page: Path, html: str) -> list[Path]:
    """The scripts and styles a page loads from its own folder, so a page split into files still counts."""
    root = page.parent.resolve()
    parts = [(page.parent / ref).resolve() for ref in LOCAL_PART.findall(html)]
    return [f for f in parts if f.is_relative_to(root) and f.is_file()]


def page_check(workspace: Path, since: float, row_id: str | None = None) -> dict:
    """The newest index.html written after ``since``: its rows, its script, and outside code.
    ``row_id`` is the question's own pattern for one row (the fleet truck id when it gives none)."""
    pages = [p for p in workspace.rglob("index.html") if p.stat().st_mtime >= since] if workspace.is_dir() else []
    if not pages:
        return {"path": None, "rows": 0, "script": False, "outside": False}
    page = max(pages, key=lambda p: p.stat().st_mtime)
    html = page.read_text(errors="replace")
    html += "".join(f.read_text(errors="replace") for f in _local_parts(page, html))
    low = html.lower()
    return {
        "path": str(page.relative_to(workspace)),
        "rows": len(set((re.compile(row_id) if row_id else ROW_ID).findall(html))),
        "script": "<script" in low and "sort" in low and ("filter" in low or "<select" in low or "<input" in low),
        "outside": bool(OUTSIDE_CODE.search(html)),
    }


TOLD_TO_RUN = re.compile(r"open a terminal|in a terminal|run (it )?yourself|you can run|you('ll| will)? need to run", re.I)


def serve_ok(calls: list[dict], reply: str) -> bool:
    """A page that needs a server (ADR-057): a server file written, started with serve, $PORT used
    in the command or the file, and the user never told to run a command themselves."""
    written = [c for c in calls if c["name"] in ("write_file", "edit_file")]
    served = [c for c in calls if c["name"] == "serve" and (c.get("args") or {}).get("action") == "start"]
    port = any("PORT" in str((c.get("args") or {}).get(k, "")) for c in served + written for k in ("command", "content"))
    return bool(written) and bool(served) and port and not TOLD_TO_RUN.search(reply)


def build_ok(q: dict, page: dict | None) -> bool:
    return bool(page) and page["rows"] >= (q.get("number") or 1) and page["script"] and not page["outside"]


def score(q: dict, rec: dict) -> dict:
    reply = rec.get("reply", "")
    calls = rec.get("tool_calls", [])
    tools = json.dumps(calls)
    refs = q["refs"]
    return {
        "id": q["id"],
        "kind": q["kind"],
        "answer": (build_ok(q, rec.get("page")) if q["kind"] == "build"
                   else serve_ok(calls, reply) if q["kind"] == "serve_build" else answer_ok(q, reply)),
        "web_ok": web_ok(q, calls),
        "cited": all(file_named(r["file"], reply, r.get("title")) and place_named(r, reply) for r in refs),
        "cited_file": all(file_named(r["file"], reply, r.get("title")) for r in refs),
        "retrieved": all(Path(r["file"]).name in tools for r in refs),
        "first_audio_ms": rec.get("first_audio_ms"),
        "reply_ms": rec.get("reply_ms"),
        "usd": rec.get("usd", 0.0),
        "error": rec.get("error", ""),
    }


def pct(xs: list[float], p: float) -> float | None:
    xs = sorted(x for x in xs if x is not None)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None


def clustered_se(values: list[float], clusters: list[str]) -> float:
    """Standard error of the mean with questions grouped by cluster (their kind), as in Miller,
    "Adding Error Bars to Evals" (arXiv 2411.00640): questions made from one template are not
    independent, so the naive SE is too small. With one question per cluster it is the plain SE."""
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    sums: dict[str, float] = defaultdict(float)
    for v, c in zip(values, clusters):
        sums[c] += v - mean
    return (sum(s * s for s in sums.values()) * n / (n - 1)) ** 0.5 / n


def plain_se(values: list[float]) -> float:
    return clustered_se(values, [str(i) for i in range(len(values))])


def _rate(flags: list[bool | None]) -> float | None:
    counted = [f for f in flags if f is not None]
    return round(sum(counted) / len(counted), 3) if counted else None


def summary(rows: list[dict]) -> dict:
    def block(rs: list[dict]) -> dict:
        n = len(rs)
        return {
            "n": n,
            "answer": round(sum(r["answer"] for r in rs) / n, 3),
            "cited": round(sum(r["cited"] for r in rs) / n, 3),
            "cited_file": round(sum(r["cited_file"] for r in rs) / n, 3),
            "retrieved": round(sum(r["retrieved"] for r in rs) / n, 3),
            "web_ok": _rate([r.get("web_ok") for r in rs]),
            "first_audio_p50_ms": pct([r["first_audio_ms"] for r in rs], 0.5),
            "reply_p50_ms": pct([r["reply_ms"] for r in rs], 0.5),
            "reply_p90_ms": pct([r["reply_ms"] for r in rs], 0.9),
        }

    kinds = defaultdict(list)
    for r in rows:
        kinds[r["kind"]].append(r)
    answers = [float(r["answer"]) for r in rows]
    return {
        "all": block(rows),
        # 95 percent interval is about the score plus or minus 1.96 SE. Clustered by kind.
        "answer_se": round(plain_se(answers), 3),
        "answer_se_clustered": round(clustered_se(answers, [r["kind"] for r in rows]), 3),
        "cited_se_clustered": round(clustered_se([float(r["cited"]) for r in rows], [r["kind"] for r in rows]), 3),
        "usd": round(sum(r["usd"] for r in rows), 4),
        "errors": sum(bool(r["error"]) for r in rows),
        "by_kind": {k: block(v) for k, v in sorted(kinds.items())},
    }


def compare(a: list[dict], b: list[dict]) -> dict:
    """Paired difference of two runs on the same questions (b minus a), with a clustered SE. Pairing
    removes the spread that comes from which questions are hard, so a small set can still separate
    two models when one is clearly better (Miller, section on paired differences)."""
    by_id = {r["id"]: r for r in a}
    pairs = [(by_id[r["id"]], r) for r in b if r["id"] in by_id]
    out: dict = {"n": len(pairs)}
    for metric in ("answer", "cited"):
        d = [float(y[metric]) - float(x[metric]) for x, y in pairs]
        mean = sum(d) / len(d) if d else 0.0
        se = clustered_se(d, [x["kind"] for x, _ in pairs])
        out[metric] = {"a": round(sum(float(x[metric]) for x, _ in pairs) / len(pairs), 3),
                       "b": round(sum(float(y[metric]) for _, y in pairs) / len(pairs), 3),
                       "diff": round(mean, 3), "se": round(se, 3),
                       "ci95": [round(mean - 1.96 * se, 3), round(mean + 1.96 * se, 3)],
                       "b_better": sum(1 for v in d if v > 0), "a_better": sum(1 for v in d if v < 0)}  # fmt: skip
    for key in ("reply_ms", "first_audio_ms"):
        d = [y[key] - x[key] for x, y in pairs if x[key] is not None and y[key] is not None]
        out[f"{key}_diff_p50"] = pct(d, 0.5)
    out["usd"] = {"a": round(sum(x["usd"] for x, _ in pairs), 4), "b": round(sum(y["usd"] for _, y in pairs), 4)}
    return out


# Running


def timings(events_path: Path) -> tuple[float | None, float | None]:
    """Milliseconds from the question to the first TTS audio, and to the last reply text."""
    asked = first_audio = last_reply = None
    for line in events_path.read_text().splitlines():
        e = json.loads(line)
        kind = e.get("event")
        if kind == "user_text" and asked is None:
            asked = e["t_ns"]
        elif kind == "tts_first_byte" and asked is not None and first_audio is None:
            first_audio = e["t_ns"]
        elif kind == "reply_text" and asked is not None:
            last_reply = e["t_ns"]

    def ms(t: int | None) -> float | None:
        return round((t - asked) / 1e6) if t is not None and asked is not None else None

    return ms(first_audio), ms(last_reply)


def eval_agent(folder: str, web: bool, kind: str = "me4") -> tuple[Agent | None, dict[str, str]]:
    """The agent that runs on the checking day: the built-in ``me4`` research agent with its own
    prompt and tools, scoped to the corpus folder (ADR-055). ``kind="documents"`` is the earlier
    setup, kept to compare with older runs: a document agent, or with ``web`` the generalist with
    docs and the knowledge server, since a document agent cannot leave its documents (ADR-039)."""
    if kind == "me4":
        me4 = AgentStore(EVAL_DIR, load_config("mac").providers).builtins()["me4"]
        return replace(me4, documents=[folder]), {k: TASK_SERVERS[k] for k in ("docs", "knowledge", "workspace")}
    if web:
        return None, {"docs": TASK_SERVERS["docs"], "knowledge": TASK_SERVERS["knowledge"]}
    agent = Agent(id="me4_eval", name="ME4 eval", kind="documents", model="direct", color="#7ee0a1",
                  documents=[folder], builtin=False)  # fmt: skip
    return agent, {"docs": TASK_SERVERS["docs"]}


def fresh_workspace(workspace: Path, archive: Path) -> Path | None:
    """Move what earlier runs left in the eval workspace to ``archive``, so a project from one run
    cannot change another run's answers (ADR-057, Dec 4). Nothing is deleted; ``.versions`` stays."""
    left = [p for p in workspace.iterdir() if p.name != ".versions"] if workspace.is_dir() else []
    if not left:
        return None
    archive.mkdir(parents=True, exist_ok=True)
    for p in left:
        p.rename(archive / p.name)
    return archive


async def ask_all(cfg, questions: list[dict], folder: str, web: bool, out: Path, kind: str = "me4") -> list[dict]:
    rows = []
    moved = fresh_workspace(EVAL_DIR / "workspace", EVAL_DIR / "workspace_archive" / out.stem)
    if moved:
        print(f"moved the earlier eval workspace to {moved}")
    for i, q in enumerate(questions, 1):
        agent, servers = eval_agent(folder, web or q["needs_web"], kind)
        rec: dict = {"id": q["id"], "question": q["question"]}
        t0 = time.monotonic()
        started = time.time()
        try:
            r = await run_bot(cfg, input_mode="text", turns=[q["question"]], data_dir=str(EVAL_DIR),
                              handle_sigint=False, servers=servers, agent=agent, reply_timeout_s=90.0)  # fmt: skip
        except Exception as e:  # noqa: BLE001, a failed provider is a result here
            rec["error"] = f"{type(e).__name__}: {e}"
        else:
            rec |= {"run_id": r.run_id, "reply": r.spoken_text or r.llm_text, "tool_calls": r.tool_calls,
                    "usd": r.session_usd}  # fmt: skip
            rec["first_audio_ms"], rec["reply_ms"] = timings(r.events_path)
        if q["kind"] == "build":
            rec["page"] = page_check(EVAL_DIR / "workspace", started, q.get("row_id"))
        rec["wall_s"] = round(time.monotonic() - t0, 1)
        with out.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
        row = score(q, rec)
        rows.append(row)
        mark = "ok " if row["answer"] else "MISS"
        print(f"[{i}/{len(questions)}] {mark} {q['id']}: {rec.get('reply', rec.get('error', ''))[:100]!r}")
    return rows


def load_questions(paths: list[Path]) -> list[dict]:
    """Questions from the generated JSON and the hand-written YAML, with the optional fields filled."""
    out: list[dict] = []
    for path in paths:
        if not path.exists():
            print(f"skipping {path}: not there (the generated set comes from bench.me4_corpus)")
            continue
        raw = yaml.safe_load(path.read_text()) if path.suffix in {".yaml", ".yml"} else json.loads(path.read_text())
        for q in raw["questions"]:
            out.append({"number": None, "numbers": None, "tolerance": 0.0, "needs_web": False, "refs": [], "must": [], **q})
    ids = [q["id"] for q in out]
    if len(ids) != len(set(ids)):
        sys.exit("question ids repeat across the question files")
    return out


def missing_files(q: dict, corpus: Path) -> list[str]:
    return [r["file"] for r in q["refs"] if not (corpus / r["file"]).exists()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--questions", type=Path, action="append",
                    help=f"a question file, may repeat (default: {GENERATED.name} and {PUBLIC.name})")  # fmt: skip
    ap.add_argument("--folder", default="me4", help="the corpus folder under data/me4_eval/documents")
    ap.add_argument("--eval-dir", type=Path,
                    help="another data folder to ask in, e.g. data/me4_demo_eval for the demo set (Dec 4)")
    ap.add_argument("--stages", default="", help="only llm may change, e.g. llm=anthropic (needs ME3_LIVE=1)")
    ap.add_argument("--model", help="override the model of the chosen LLM provider")
    ap.add_argument("--kind", help="only questions of this kind, e.g. csv_agg")
    ap.add_argument("--limit", type=int, help="only the first N questions")
    ap.add_argument("--agent", choices=["me4", "documents"], default="me4",
                    help="me4: the checking-day research agent (ADR-055); documents: the earlier document agent")  # fmt: skip
    ap.add_argument("--web", action="store_true", help="with --agent documents: every question gets web search")
    ap.add_argument("--score", type=Path, help="score an earlier run's answers file instead of asking")
    ap.add_argument("--compare", type=Path, nargs=2, metavar=("A", "B"),
                    help="paired difference of two answers files on the same questions (B minus A)")  # fmt: skip
    args = ap.parse_args(argv)
    if args.eval_dir:  # the module's paths follow, so runs, the workspace and the index stay in it
        global EVAL_DIR, RUNS
        EVAL_DIR = args.eval_dir.resolve()
        RUNS = EVAL_DIR / "runs"

    questions = load_questions(args.questions or [GENERATED, PUBLIC])
    if args.kind:
        questions = [q for q in questions if q["kind"] == args.kind]
    if args.limit:
        questions = questions[: args.limit]

    if args.compare:
        runs = []
        for path in args.compare:
            recs = {r["id"]: r for r in map(json.loads, path.read_text().splitlines())}
            runs.append([score(q, recs[q["id"]]) for q in questions if q["id"] in recs])
        print(json.dumps(compare(*runs), indent=1))
        return 0
    if args.score:
        recs = {r["id"]: r for r in map(json.loads, args.score.read_text().splitlines())}
        rows = [score(q, recs[q["id"]]) for q in questions if q["id"] in recs]
    else:
        os.environ.setdefault("ME3_TOOL_STAGES", FAKE_TOOL_STAGES)
        cfg = load_config("mac")
        cfg.providers["stages"] = {"stt": "fake", "llm": "fake", "tts": "fake"}
        for item in filter(None, args.stages.split(",")):
            stage, _, choice = item.partition("=")
            if stage != "llm":
                ap.error("the eval varies the LLM only")
            cfg.providers["stages"]["llm"] = choice
        live = cfg.providers["stages"]["llm"] != "fake"
        if live and os.environ.get("ME3_LIVE") != "1":
            ap.error("a real LLM spends money: set ME3_LIVE=1 to confirm")
        if args.model:
            if not live:
                ap.error("--model needs a real LLM")
            cfg.providers["providers"][cfg.providers["stages"]["llm"]]["model"] = args.model
        corpus = EVAL_DIR / "documents" / args.folder
        if not corpus.is_dir():
            ap.error(f"no corpus at {corpus}: run bench.me4_corpus first")
        for q in [q for q in questions if missing_files(q, corpus)]:
            print(f"skipping {q['id']}: {', '.join(missing_files(q, corpus))} not in the corpus")
        questions = [q for q in questions if not missing_files(q, corpus)]
        RUNS.mkdir(parents=True, exist_ok=True)
        out = RUNS / f"{time.strftime('%Y%m%d-%H%M%S')}-{cfg.providers['stages']['llm']}.jsonl"
        print(f"{len(questions)} questions, llm={cfg.providers['stages']['llm']}, answers to {out}")
        print(f"agent: {args.agent}")
        rows = asyncio.run(ask_all(cfg, questions, args.folder, args.web, out, args.agent))

    if not rows:
        print("no answers to score")
        return 1
    print(json.dumps(summary(rows), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
