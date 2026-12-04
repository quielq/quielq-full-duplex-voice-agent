"""The ME4 practice corpus and its scorer. No LLM, no network."""

from __future__ import annotations

import csv
import json
from collections import Counter

import pytest
from pypdf import PdfReader

from bench import me4_corpus as corpus
from bench import me4_eval as ev


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("me4")
    out, qpath = root / "documents" / "me4", root / "q.json"
    meta = corpus.build(out, seed=7, rows=2000, filler_mb=0.2, questions_path=qpath)
    return out, qpath, meta


def test_corpus_has_every_format(built):
    out, _, meta = built
    kinds = Counter(p.suffix for p in out.rglob("*") if p.is_file())
    for suffix in [".md", ".docx", ".pptx", ".pdf", ".csv", ".xlsx"]:
        assert kinds[suffix] >= 1, suffix
    assert meta["filler_files"] >= 1


def test_same_seed_same_questions(built, tmp_path):
    _, _, meta = built
    again = corpus.build(tmp_path / "me4", seed=7, rows=2000, filler_mb=0, questions_path=tmp_path / "q.json")
    assert again["questions"] == meta["questions"]


def test_questions_are_outside_the_documents(built):
    out, qpath, _ = built
    assert not qpath.is_relative_to(out)


def test_scanned_memo_has_no_text_layer(built):
    out, _, _ = built
    pages = PdfReader(out / "archive" / "signed_lease_memo_scan.pdf").pages
    assert len(pages) == 2 and not "".join(p.extract_text() or "" for p in pages).strip()


def test_chart_numbers_are_not_in_the_slide_text(built):
    from pptx import Presentation

    out, _, meta = built
    slide = Presentation(out / "board" / "fleet_strategy_2027.pptx").slides[3]
    text = " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)
    image_qs = [q for q in meta["questions"] if q["kind"] == "pptx_image"]
    assert image_qs and all(q["refs"][0]["slide"] == 4 for q in image_qs)
    assert not any(ch.isdigit() for ch in text)


def test_csv_gold_matches_the_file(built):
    out, _, meta = built
    rows = list(csv.DictReader((out / "data" / "shipments_2026.csv").open()))
    for q in (q for q in meta["questions"] if q["kind"] == "csv_agg" and "delayed" in q["question"]):
        words = q["question"].removeprefix("How many shipments from ").removesuffix(" 2026?")
        hub, month = words.split(" were delayed in ")
        m = corpus.YEAR_MONTHS.index(month) + 1
        n = sum(1 for r in rows if r["origin_hub"] == hub and int(r["date"][5:7]) == m and r["status"] == "delayed")
        assert q["number"] == n


def test_every_question_has_refs_unless_unanswerable(built):
    _, _, meta = built
    for q in meta["questions"]:
        assert bool(q["refs"]) != (q["kind"] == "unanswerable"), q["id"]
    assert len(meta["questions"]) >= 45


@pytest.mark.parametrize("text,value", [
    ("fourteen days", 14), ("two hundred thirty-five thousand", 235_000), ("one point two five times", 1.25),
    ("PHP 1,234,500", 1_234_500), ("That is seven. Seven trucks.", 7), ("about 2.5 million pesos", 2_500_000), ("33.5M", 33_500_000),
])  # fmt: skip
def test_numbers_in(text, value):
    assert value in ev.numbers_in(text)


def q(kind="lookup", answer="14 days", number=14.0, refs=None, tolerance=0.0):
    return {"id": "x", "kind": kind, "answer": answer, "number": number, "tolerance": tolerance,
            "refs": refs if refs is not None else [{"file": "handbook/employee_handbook.md"}]}  # fmt: skip


def test_answer_numbers_and_words():
    assert ev.answer_ok(q(), "Regular employees get fourteen days.")
    assert ev.answer_ok(q(), "You get 14.")
    assert not ev.answer_ok(q(), "You get 12 days, per the 2024 edition.")
    assert ev.answer_ok(q(number=1000.0, tolerance=0.1), "about 1,080 dollars")
    assert not ev.answer_ok(q(number=1000.0, tolerance=0.1), "about 1,200 dollars")
    assert ev.answer_ok(q(answer="March 5, 2027", number=None), "The vote moved to March 5, 2027.")
    assert not ev.answer_ok(q(answer="March 5, 2027", number=None), "Sometime in 2027.")


def test_a_refusal_never_counts_even_with_a_matching_number():
    two = q(number=2, answer="2 trucks")
    reply = "I couldn't find any plan for Iloilo. The closest were two ADB and World Bank outlooks."
    assert not ev.answer_ok(two, reply)
    assert not ev.answer_ok(two, "None mention it, and I can only answer from your documents. Two reports...")
    assert ev.answer_ok(two, "Two trucks are planned for Iloilo, per slide 4.")


def test_short_text_answers_need_every_key_word():
    which = q(answer="the sixth annual report, for 1905", number=None)
    assert ev.answer_ok(which, "It is the Sixth Annual Report of the Philippine Commission, 1905.")
    assert not ev.answer_ok(which, "It is the annual report from 1905.")
    day = q(answer="January 10, 2027", number=None)
    assert ev.answer_ok(day, "The vote moved to January 10, 2027.")
    assert not ev.answer_ok(day, "The vote moved to January 2027.")


def test_unanswerable_needs_a_plain_no():
    u = q(kind="unanswerable", number=None, refs=[])
    assert ev.answer_ok(u, "The documents don't mention a dental benefit cap.")
    assert ev.answer_ok(u, "I couldn't find that in the files.")
    assert not ev.answer_ok(u, "The cap is 20,000 pesos.")


def test_citation_needs_the_whole_title_and_the_page():
    pdf = q(refs=[{"file": "safety/incident_review_2026.pdf", "page": 2}])
    row = ev.score(pdf, {"reply": "Two people, per the incident review, page 2."})
    assert row["cited"] and row["cited_file"]
    row = ev.score(pdf, {"reply": "Two people, per the incident review."})
    assert row["cited_file"] and not row["cited"]
    row = ev.score(q(), {"reply": "Regular employees get 14 days."})
    assert not row["cited_file"]  # "employees" alone is not the employee handbook


def test_retrieved_reads_the_tool_calls():
    calls = [{"name": "read_document", "args": {"path": "me4/handbook/employee_handbook.md"}}]
    assert ev.score(q(), {"reply": "", "tool_calls": calls})["retrieved"]
    assert not ev.score(q(), {"reply": "", "tool_calls": []})["retrieved"]


def test_timings_from_events(tmp_path):
    p = tmp_path / "e.jsonl"
    events = [{"event": "user_text", "t_ns": 1_000_000_000}, {"event": "tts_first_byte", "t_ns": 1_800_000_000},
              {"event": "reply_text", "t_ns": 2_500_000_000}]  # fmt: skip
    p.write_text("\n".join(map(json.dumps, events)))
    assert ev.timings(p) == (800, 1500)


def test_summary_by_kind():
    rows = [ev.score(q(), {"reply": "14 days, employee handbook", "reply_ms": 900}),
            ev.score(q(kind="csv_agg"), {"reply": "no idea", "reply_ms": 1500})]  # fmt: skip
    s = ev.summary(rows)
    assert s["all"]["answer"] == 0.5 and s["by_kind"]["lookup"]["cited"] == 1.0


def test_public_questions_load_and_point_at_public_files():
    qs = ev.load_questions([ev.PUBLIC])
    assert len(qs) >= 15
    for x in qs:
        assert x["refs"] and all(r["file"].startswith("public/") and r.get("page") for r in x["refs"]), x["id"]


def test_several_numbers_must_all_appear():
    both = q(number=None, answer="5.3 and 5.0")
    both["numbers"] = [5.3, 5.0]
    assert ev.answer_ok(both, "The World Bank said 5.3 percent; the ADB later said 5.0 percent.")
    assert not ev.answer_ok(both, "The World Bank said 5.3 percent.")


def test_questions_without_their_files_are_skipped(tmp_path):
    (tmp_path / "public").mkdir()
    (tmp_path / "public" / "a.pdf").write_bytes(b"%PDF")
    have = q(refs=[{"file": "public/a.pdf", "page": 1}])
    lack = q(refs=[{"file": "public/b.pdf", "page": 1}])
    assert ev.missing_files(have, tmp_path) == []
    assert ev.missing_files(lack, tmp_path) == ["public/b.pdf"]


def test_repeated_ids_across_files_are_refused(tmp_path):
    a = tmp_path / "a.yaml"
    a.write_text("questions:\n  - {id: x, kind: k, question: q, answer: a}\n")
    with pytest.raises(SystemExit):
        ev.load_questions([a, a])


def test_the_eval_runs_the_checking_day_agent_by_default():
    agent, servers = ev.eval_agent("me4_practice", web=False)
    assert agent.id == "me4" and agent.kind == "research" and agent.documents == ["me4_practice"]
    assert set(servers) == {"docs", "knowledge", "workspace"}  # it builds pages too (ADR-056)
    old, old_servers = ev.eval_agent("me4", web=False, kind="documents")
    assert old.kind == "documents" and set(old_servers) == {"docs"}


def test_a_spoken_page_and_a_split_amount_count():
    assert ev.place_named({"page": 7}, "per the World Bank update, page seven, growth was")
    assert ev.place_named({"slide": 4}, "on slide 4") and not ev.place_named({"page": 7}, "page seventy")
    assert 14_182_000 in ev.numbers_in("revenue was 14 million 182 thousand pesos")


def test_error_bars_grow_when_a_kind_fails_together():
    values = [1.0] * 6 + [0.0] * 4
    spread = ["a", "b", "c", "d", "e", "f", "a", "b", "c", "d"]
    together = ["a"] * 6 + ["b"] * 4
    assert ev.clustered_se(values, together) > ev.clustered_se(values, spread)
    assert abs(ev.plain_se(values) - (0.6 * 0.4 / 9) ** 0.5) < 1e-9


def test_compare_pairs_the_same_questions():
    a = [{"id": "q1", "kind": "k", "answer": False, "cited": True, "reply_ms": 900, "first_audio_ms": 500, "usd": 0.001},
         {"id": "q2", "kind": "k", "answer": True, "cited": True, "reply_ms": 800, "first_audio_ms": 400, "usd": 0.001}]
    b = [dict(a[0], answer=True, reply_ms=1500, usd=0.02), dict(a[1], reply_ms=1200, usd=0.02)]
    out = ev.compare(a, b)
    assert out["n"] == 2 and out["answer"]["diff"] == 0.5 and out["answer"]["b_better"] == 1
    assert out["reply_ms_diff_p50"] in (400, 600)


def test_spoken_forms_a_careful_reply_uses():
    assert 12_975_000 in ev.words_to_numbers("revenue was twelve million, nine hundred seventy-five thousand pesos")
    assert 1.5 in ev.words_to_numbers("paid at one and a half times the hourly rate")
    assert ev.words_to_numbers("That is seven. Seven trucks") == [7, 7]  # a full stop still ends a number
    assert ev.NOT_FOUND.search("The documents don't give a dental benefit cap for employees.")
    assert not ev.NOT_FOUND.search("The documents give a cap of five thousand pesos.")
    # r5's way of saying it, Dec 4 (unanswerable_51)
    assert ev.NOT_FOUND.search("Nothing in the company's documents mentions fourth quarter 2026 revenue.")
    assert ev.NOT_FOUND.search("I checked and found no fourth quarter 2026 revenue figure.")


def test_fresh_workspace_moves_earlier_projects_aside(tmp_path):
    ws, archive = tmp_path / "workspace", tmp_path / "archive" / "run1"
    (ws / ".versions").mkdir(parents=True)
    (ws / "shipment-lookup").mkdir()
    (ws / "shipment-lookup" / "server.py").write_text("print(1)")
    (ws / ".services").mkdir()
    assert ev.fresh_workspace(ws, archive) == archive
    assert sorted(p.name for p in ws.iterdir()) == [".versions"]
    assert (archive / "shipment-lookup" / "server.py").read_text() == "print(1)"
    assert ev.fresh_workspace(ws, tmp_path / "archive" / "run2") is None  # nothing left to move


# Which source, and pages it builds (ADR-056)


def test_the_corpus_asks_about_sources_and_a_page(built):
    _, _, meta = built
    kinds = Counter(q["kind"] for q in meta["questions"])
    assert kinds["org_not_web"] == 2 and kinds["named_public"] == 1 and kinds["build"] == 1
    assert kinds["serve_build"] == 1
    build = next(q for q in meta["questions"] if q["kind"] == "build")
    assert build["number"] == 120 and build["refs"][0]["sheet"] == "trucks"
    maker = next(q for q in meta["questions"] if q["kind"] == "named_public")
    assert any(m in maker["answer"] for m in set(corpus.MAKERS.values()))


def _q(kind, needs_web=False):
    return {"id": "x", "kind": kind, "question": "", "answer": "x", "number": 3, "numbers": None,
            "tolerance": 0.0, "needs_web": needs_web, "refs": []}


def test_web_ok_scores_the_source_choice():
    web = [{"name": "search", "args": {"query": "isuzu forward"}}]
    docs = [{"name": "query_table", "args": {"sql": "select 1"}}]
    assert ev.web_ok(_q("org_not_web"), docs) is True and ev.web_ok(_q("org_not_web"), web) is False
    assert ev.web_ok(_q("unanswerable"), web) is False
    assert ev.web_ok(_q("web", needs_web=True), web) is True and ev.web_ok(_q("web", needs_web=True), docs) is False
    assert ev.web_ok(_q("named_public", needs_web=True), docs) is None  # the maker may be known already
    assert ev.web_ok(_q("lookup"), web) is None
    assert ev.summary([ev.score(_q("org_not_web"), {"reply": "", "tool_calls": docs})])["all"]["web_ok"] == 1.0


def test_page_check_counts_rows_script_and_outside_code(tmp_path):
    rows = "".join(f"<tr><td>T-{n:03d}</td></tr>" for n in range(1, 4))
    page = tmp_path / "trucks" / "index.html"
    page.parent.mkdir()
    page.write_text(f"<table>{rows}</table><input id=filter><script>function sortBy(){{}}</script>")
    got = ev.page_check(tmp_path, since=0)
    assert got == {"path": "trucks/index.html", "rows": 3, "script": True, "outside": False}
    assert ev.build_ok(_q("build"), got)
    assert not ev.build_ok({**_q("build"), "number": 4}, got)  # a row missing
    page.write_text(page.read_text() + '<script src="https://cdn.example/x.js"></script>')
    assert not ev.build_ok(_q("build"), ev.page_check(tmp_path, since=0))
    assert ev.page_check(tmp_path, since=page.stat().st_mtime + 10)["path"] is None  # an old page
    assert ev.score(_q("build"), {"reply": "done", "page": got})["answer"]


def test_page_check_reads_the_pages_own_scripts(tmp_path):
    site = tmp_path / "fleet"
    site.mkdir()
    (site / "index.html").write_text('<select id=hub></select><script src="data.js"></script><script src="app.js"></script>')
    (site / "data.js").write_text("const TRUCKS = [" + ",".join(f'["T-{n:03d}"]' for n in range(1, 4)) + "];")
    (site / "app.js").write_text("function sortBy(){}")
    (tmp_path / "secret.js").write_text("T-999")  # outside the page's folder: never read
    (site / "index.html").write_text((site / "index.html").read_text() + '<script src="../secret.js"></script>')
    got = ev.page_check(tmp_path, since=0)
    assert got == {"path": "fleet/index.html", "rows": 3, "script": True, "outside": False}


def test_serve_ok_wants_a_server_started_on_its_port_and_no_chores_for_the_user():
    wrote = {"name": "write_file", "args": {"path": "ships/server.py", "content": "..."}}
    served = {"name": "serve", "args": {"action": "start", "name": "ships", "command": 'python3 server.py "$PORT"'}}
    fixed = {"name": "serve", "args": {"action": "start", "name": "ships", "command": "python3 server.py 8000"}}
    assert ev.serve_ok([wrote, served], "It is running. Want me to open it?")
    assert not ev.serve_ok([wrote, fixed], "It is running.")  # a port it picked itself
    reads_env = {"name": "write_file", "args": {"path": "s.py", "content": "port = int(os.environ['PORT'])"}}
    assert ev.serve_ok([reads_env, fixed], "Ready.")  # the file reads $PORT itself
    assert not ev.serve_ok([wrote], "Open a terminal and run python3 server.py.")
    assert not ev.serve_ok([wrote, served], "To start it, open a terminal in the folder.")
    assert ev.score(_q("serve_build"), {"reply": "Ready.", "tool_calls": [wrote, served]})["answer"]


# Demo set (Dec 4, ADR-058)

def test_a_build_question_may_give_its_own_row_pattern(tmp_path):
    page = tmp_path / "reorder" / "index.html"
    page.parent.mkdir()
    page.write_text('<script src="data.js"></script><input id=filter><script>function sortBy(){}</script>')
    (page.parent / "data.js").write_text("const ROWS=[" + ",".join(f'"SE7-BEVR-{n:04d}"' for n in range(28)) + "]")
    assert ev.page_check(tmp_path, since=0)["rows"] == 0  # no truck ids
    got = ev.page_check(tmp_path, since=0, row_id=r"\bSE7-[A-Z]+-\d{4}\b")
    assert got["rows"] == 28 and ev.build_ok({**_q("build"), "number": 28}, got)


def test_a_ref_title_names_the_file_as_it_is_said():
    path = "me4/7-11_Store_Inventory_v2_no_circular_refs.xlsx"
    said = "per the 7-Eleven store inventory workbook, Categories sheet"
    assert not ev.file_named(path, said)  # nobody says "v2 no circular refs"
    assert ev.file_named(path, said, "store inventory")
    assert not ev.file_named(path, "per the branch directory", "store inventory")


def test_must_words_catch_a_partial_answer():
    """Dec 4: one best seller of a tie, and one blocked course of three (ADR-059)."""
    from bench.me4_eval import answer_ok

    q = {"kind": "biz_inventory", "answer": "a tie at 173", "numbers": [173], "must": ["Rebisco", "Century"]}
    assert not answer_ok(q, "Rebisco Mild 3s Pack sold 173 units.")
    assert answer_ok(q, "It's a tie: Rebisco Mild 3s Pack and Century Can 230g, 173 units each.")
    q = {"kind": "logic", "answer": "AI 301, AI 302 and AI 303", "must": ["301", "302", "303"]}
    assert not answer_ok(q, "Only AI 303 is blocked.")
    assert answer_ok(q, "AI 301, AI 302 and AI 303 are blocked.")
