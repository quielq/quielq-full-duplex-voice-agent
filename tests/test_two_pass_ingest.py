"""Two-pass ingest (ADR-052): page and slide locations, the zip intake, and the vision queue. No network."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from bench import me4_corpus as corpus
from bench.cost_ledger import CostLedger, SpendRefused
from servers import doc_index, doc_tables, vision
from servers.documents import extract_units
from servers.tasks.docs import server as docs


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("me4") / "documents" / "me4"
    corpus.build(out, seed=7, rows=300, filler_mb=0, questions_path=out.parent.parent / "q.json")
    return out


@pytest.fixture
def data(built, tmp_path, monkeypatch):
    """A fresh index over a copy of the corpus, scoped as the ME4 agent would be."""
    import shutil

    shutil.copytree(built, tmp_path / "documents" / "me4")
    monkeypatch.setenv("ME3_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ME3_DOC_SCOPE", "me4")
    monkeypatch.setenv("ME3_VISION_BACKGROUND", "0")
    monkeypatch.setattr(docs, "_scope_indexed", False)
    monkeypatch.setattr(docs, "_vision", None)
    monkeypatch.setattr(docs, "_vision_checked", False)
    return tmp_path


def with_fake_vision(monkeypatch, texts=None) -> vision.FakeVision:
    fake = vision.FakeVision(texts)
    monkeypatch.setattr(docs, "_vision", vision.VisionPass(fake))
    monkeypatch.setattr(docs, "_vision_checked", True)
    return fake


# Units


def test_every_unit_knows_its_place(built):
    deck = extract_units(built / "board" / "fleet_strategy_2027.pptx")
    assert [u.loc for u in deck] == [f"slide {n}" for n in range(1, len(deck) + 1)]
    assert "January" in deck[5].text and "Speaker notes" in deck[5].text
    assert deck[3].visual and not deck[2].visual  # the chart slide is only a picture
    pdf = extract_units(built / "safety" / "incident_review_2026.pdf")
    assert [u.loc for u in pdf] == ["page 1", "page 2", "page 3"] and not any(u.visual for u in pdf)
    scan = extract_units(built / "archive" / "signed_lease_memo_scan.pdf")
    assert all(u.visual and not u.text.strip() for u in scan)
    sheets = extract_units(built / "data" / "fleet_register.xlsx")
    assert [u.loc for u in sheets] == ["sheet trucks", "sheet staff"]


def test_docx_tables_and_headings_are_read(built):
    text = extract_units(built / "finance" / "q3_2026_report.docx")[0].text
    assert "Region: Visayas; July:" in text  # a table row with its column names
    assert text.startswith("# ")


# Search and read with locations


def test_search_cites_the_page_and_the_slide(data):
    hit = docs.local_search("vote moved January")["results"][0]
    assert hit["path"] == "me4/board/fleet_strategy_2027.pptx" and hit["loc"] == "slide 6"
    table = docs.local_search("Visayas September revenue")["results"][0]
    assert table["path"].endswith("q3_2026_report.docx") and "Visayas" in table["text"]
    pdf = docs.local_search("incident review injured")["results"]
    assert any(r["loc"].startswith("page ") for r in pdf if r["path"].endswith(".pdf"))


def test_read_document_reads_a_real_page_and_slide(data):
    page = docs.read_document("me4/safety/incident_review_2026.pdf", page=2)
    assert page["loc"] == "page 2" and page["pages"] == 3
    assert "has 3 pages" in docs.read_document("me4/safety/incident_review_2026.pdf", page=9)["error"]
    slide = docs.read_document("me4/board/fleet_strategy_2027.pptx", page=6)
    assert slide["loc"] == "slide 6" and "January" in slide["text"]


def test_read_document_picks_a_sheet(data):
    staff = docs.read_document("me4/data/fleet_register.xlsx", sheet="staff")
    assert staff["loc"] == "sheet staff" and staff["sheets"] == ["trucks", "staff"]
    assert "the sheets are trucks, staff" in docs.read_document("me4/data/fleet_register.xlsx", sheet="cars")["error"]


def test_search_document_gives_locations(data):
    m = docs.search_document("me4/board/fleet_strategy_2027.pptx", mode="pattern", pattern="January")
    assert m["matches"][0]["loc"] == "slide 6"


# The vision queue


def test_scanned_pages_wait_and_are_listed(data):
    docs.local_search("lease")
    with doc_index.opened() as db:
        queued = db.execute("SELECT path, loc, status FROM vision ORDER BY path, loc").fetchall()
    assert ("page 1", "pending") in [(loc, s) for p, loc, s in queued if p.endswith("scan.pdf")]
    assert any(p.endswith(".pptx") and loc == "slide 4" for p, loc, _ in queued)
    listed = {d["path"]: d for d in docs.list_documents()["documents"]}
    assert listed["me4/archive/signed_lease_memo_scan.pdf"]["pages_waiting_for_vision"] == 2
    assert listed["me4/archive/signed_lease_memo_scan.pdf"]["pages"] == 2


def test_with_vision_off_a_scan_says_so(data):
    page = docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=1)
    assert page["note"] == docs.NO_TEXT and not page["text"].strip()


def test_reading_a_scanned_page_reads_it_now_and_indexes_it(data, monkeypatch):
    fake = with_fake_vision(monkeypatch, {"signed_lease_memo_scan.pdf, page 2": "Warehouse at Mandaue, Cebu."})
    docs.local_search("lease")
    page = docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=2)
    assert page["text"] == "Warehouse at Mandaue, Cebu." and page["read_from"] == "page image"
    assert fake.calls == ["signed_lease_memo_scan.pdf, page 2"]
    hit = docs.local_search("Mandaue warehouse")["results"][0]
    assert hit["loc"] == "page 2" and hit["read_from"] == "page image"
    docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=2)
    assert len(fake.calls) == 1  # read once, then from the index


def test_the_background_pass_reads_the_pages_the_agent_looked_at_first(data, monkeypatch):
    docs.local_search("lease")
    vp = vision.VisionPass(vision.FakeVision(), concurrency=1)
    vision.VisionPass.bump([str((data / "documents" / "me4" / "archive" / "signed_lease_memo_scan.pdf").resolve())])
    with doc_index.opened() as db:
        first = vp._claim(db)
    assert first[0].endswith("scan.pdf")
    vp._set(*first, "pending")
    assert vp.run_until_empty() == 3  # two scan pages and the chart slide
    with doc_index.opened() as db:
        assert doc_index.vision_waiting(db) == 0
    progress = json.loads((data / "ingest_progress.json").read_text())
    assert progress["vision_waiting"] == 0


def usage(i=1400, o=300):
    return SimpleNamespace(input_tokens=i, output_tokens=o)


class FakeClient:
    def __init__(self):
        self.messages = self
        self.sent = []

    def create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(usage=usage(), stop_reason="end_turn", content=[SimpleNamespace(type="text", text="Rent 85,000")])


def test_a_live_read_is_capped_and_recorded(tmp_path):
    prices = {"input_per_token": 1e-7, "output_per_token": 5e-7}
    books = CostLedger(tmp_path / "l.jsonl", {"anthropic_vision": 1.0})
    client = FakeClient()
    text, usd = vision.AnthropicVision(books, "claude-haiku-5-5", 2048, prices, client).read([(b"x", "image/jpeg")], "p1")
    assert text == "Rent 85,000" and usd == pytest.approx(1400e-7 + 300 * 5e-7)
    assert books.spent_today("anthropic_vision") == pytest.approx(usd)
    sent = client.sent[0]
    assert sent["thinking"] == {"type": "disabled"} and sent["messages"][0]["content"][0]["type"] == "image"
    with pytest.raises(SpendRefused):
        vision.AnthropicVision(CostLedger(tmp_path / "z.jsonl", {}), "m", 10, prices, client).read([], "p1")


def test_a_zero_cap_leaves_the_page_waiting(data, monkeypatch):
    refused = vision.AnthropicVision(CostLedger(data / "z.jsonl", {}), "m", 10, {}, FakeClient())
    monkeypatch.setattr(docs, "_vision", vision.VisionPass(refused))
    monkeypatch.setattr(docs, "_vision_checked", True)
    docs.local_search("lease")
    page = docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=1)
    assert page["note"] == docs.NO_TEXT
    with doc_index.opened() as db:
        assert db.execute("SELECT count(*) FROM vision WHERE status = 'pending'").fetchone()[0] == 3


def test_a_scan_page_renders_for_the_model(built):
    (data, media), = vision.images_for(built / "archive" / "signed_lease_memo_scan.pdf", "page 1")
    assert media == "image/jpeg" and data[:2] == b"\xff\xd8"


# The fast pass and the zip


def test_queue_puts_prose_first(tmp_path):
    for name, size in [("a.csv", 10), ("b.pdf", 50), ("c.md", 900), ("d.docx", 5), ("e.pdf", 20)]:
        (tmp_path / name).write_bytes(b"x" * size)
    order = [p.name for p in doc_index.queue_order(list(tmp_path.iterdir()))]
    assert order == ["c.md", "d.docx", "e.pdf", "b.pdf", "a.csv"]


def test_parallel_fast_pass_matches_and_a_second_waits(data, monkeypatch):
    root = data / "documents" / "me4"
    result = doc_index.fast_pass([root], procs=3)
    assert result["indexed"] >= 7 and not result["failed"]
    with doc_index.ingest_lock(wait=True):
        assert doc_index.fast_pass([root], wait=False)["busy"]
    assert doc_index.fast_pass([root])["unchanged"] == result["indexed"]


def make_zip(entries: dict[str, bytes], links=()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in entries.items():
            z.writestr(name, body)
        for name in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = 0o120777 << 16
            z.writestr(info, "target")
    return buf.getvalue()


def test_unzip_skips_mac_folders_and_refuses_escapes(tmp_path):
    good = tmp_path / "good.zip"
    good.write_bytes(make_zip({"a/notes.md": b"hi", "__MACOSX/a/._notes.md": b"x", "a/.DS_Store": b"x"}))
    assert doc_index.unzip(good, tmp_path / "out") == 1 and (tmp_path / "out" / "a" / "notes.md").exists()
    for bad, links in [({"../evil.md": b"x"}, ()), ({}, ("a/link",))]:
        p = tmp_path / "bad.zip"
        p.write_bytes(make_zip(bad, links))
        with pytest.raises(doc_index.ZipRefused):
            doc_index.unzip(p, tmp_path / "out2")
    with pytest.raises(doc_index.ZipRefused):
        doc_index.unzip(good, tmp_path / "out3", max_bytes=1)


def test_the_face_shows_one_ingest_line():
    from harness.ui import ingest_line

    assert ingest_line({}, 100) == ""
    assert ingest_line({"running": True, "files_done": 3, "files_total": 40, "updated": 99}, 100) == \
        "Reading documents: 3 of 40 files"
    assert ingest_line({"running": True, "files_done": 3, "files_total": 40, "updated": 0}, 1000) == ""  # stopped
    assert ingest_line({"running": False, "vision_waiting": 12, "updated": 0}, 1000) == "Reading 12 scanned pages"
    assert "budget used" in ingest_line({"vision_waiting": 12, "vision_refused": "cap"}, 5)
    assert ingest_line({"running": False, "vision_waiting": 0, "updated": 99}, 100) == ""


def test_pages_render_from_several_threads(built):
    """pdfium is not thread safe; the background pass renders four pages at once (Dec 2 run: 898 failed)."""
    from concurrent.futures import ThreadPoolExecutor

    scan = built / "archive" / "signed_lease_memo_scan.pdf"
    with ThreadPoolExecutor(4) as pool:
        out = list(pool.map(lambda i: vision.images_for(scan, f"page {1 + i % 2}"), range(16)))
    assert all(len(o) == 1 for o in out)


def test_a_failed_read_is_counted_and_named(data, monkeypatch):
    docs.local_search("lease")

    class Broken:
        def read(self, images, where):
            raise TimeoutError("slow")

    vp = vision.VisionPass(Broken(), concurrency=2)
    vp.run_until_empty()
    assert vp.read_ok == 0 and vp.failures == 9 and vp.last_error == "TimeoutError: slow"  # 3 units, 3 tries each


def test_a_page_read_earlier_is_served_with_vision_off(data, monkeypatch):
    with_fake_vision(monkeypatch, {"signed_lease_memo_scan.pdf, page 1": "Lease memo, page one."})
    docs.local_search("lease")
    docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=1)
    monkeypatch.setattr(docs, "_vision", None)  # the stage is off now
    page = docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=1)
    assert page["text"] == "Lease memo, page one." and page["read_from"] == "page image"


def test_a_relative_data_dir_still_keys_files_by_absolute_path(data, monkeypatch):
    monkeypatch.chdir(data)
    monkeypatch.setenv("ME3_DATA_DIR", ".")
    doc_index.fast_pass([doc_index.documents_dir() / "me4"], procs=1)
    with doc_index.opened() as db:
        assert all(Path(p).is_absolute() for (p,) in db.execute("SELECT path FROM files"))


def test_search_document_sees_what_vision_read(data, monkeypatch):
    with_fake_vision(monkeypatch, {"signed_lease_memo_scan.pdf, page 2": "Rent PHP 810,000 a month."})
    docs.local_search("lease")
    docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=2)
    m = docs.search_document("me4/archive/signed_lease_memo_scan.pdf", mode="pattern", pattern="810,000")
    assert m["matches"][0]["loc"] == "page 2"


def test_a_rebuild_reuses_what_vision_read(data, monkeypatch):
    fake = with_fake_vision(monkeypatch, {"signed_lease_memo_scan.pdf, page 2": "Rent PHP 810,000."})
    docs.local_search("lease")
    docs.read_document("me4/archive/signed_lease_memo_scan.pdf", page=2)
    doc_index.fast_pass([data / "documents" / "me4"], rebuild=True, procs=1)
    with doc_index.opened() as db:
        state = db.execute("SELECT status FROM vision WHERE path LIKE '%memo_scan.pdf' AND loc = 'page 2'").fetchone()
    assert state == ("done",)
    assert docs.local_search("Rent 810,000")["results"][0]["loc"] == "page 2"
    assert len(fake.calls) == 1  # not read again


# Tables as read-only SQL (ADR-053)


def test_tables_load_with_number_columns(data):
    names = {t["table"]: t for t in docs.list_tables()["tables"]}
    trucks = names["fleet_register_trucks"]
    assert trucks["loc"] == "sheet trucks" and trucks["rows"] == 120 and len(trucks["sample"]) == 3
    assert {c["name"]: c["type"] for c in trucks["columns"]}["year"] == "INTEGER"
    report = next(t for t in names.values() if t["path"].endswith("q3_2026_report.docx"))
    assert report["loc"] == "table 1" and {c["type"] for c in report["columns"][1:]} == {"INTEGER"}


def test_query_counts_and_names_its_source(data):
    out = docs.query_table("SELECT count(*) FROM fleet_register_trucks WHERE year < 2018")
    assert isinstance(out["rows"][0][0], int)
    assert out["sources"] == [{"table": "fleet_register_trucks", "path": "me4/data/fleet_register.xlsx", "loc": "sheet trucks"}]


@pytest.mark.parametrize("sql,why", [
    ("DELETE FROM fleet_register_trucks", "only a SELECT"),
    ("SELECT 1; SELECT 2", "one statement"),
    ("SELECT * FROM catalog", "not in this agent"),
    ("ATTACH DATABASE 'x.db' AS x", "only a SELECT"),
    ("SELECT * FROM nope", "no such table"),
])  # fmt: skip
def test_query_refuses_anything_but_one_read(data, sql, why):
    docs.list_tables()
    assert why in docs.query_table(sql)["error"]


def test_query_sees_only_its_scope(data, monkeypatch):
    other = data / "documents" / "other"
    other.mkdir()
    (other / "secret.csv").write_text("a,b\n1,2\n3,4\n")
    monkeypatch.delenv("ME3_DOC_SCOPE")
    docs.index_documents()
    monkeypatch.setenv("ME3_DOC_SCOPE", "me4")
    assert "secret" not in {t["table"] for t in docs.list_tables()["tables"]}
    assert "not in this agent" in docs.query_table("SELECT * FROM secret")["error"]
    shadow = docs.query_table("WITH secret AS (SELECT 9 AS a) SELECT * FROM secret")
    assert shadow["rows"] == [[9]] and shadow["sources"] == []  # the CTE, never the stored table


def test_a_long_query_is_stopped_and_rows_are_capped(data, monkeypatch):
    docs.list_tables()
    monkeypatch.setattr(doc_tables, "TIME_LIMIT_S", 0.05)
    slow = ("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n, fleet_register_trucks")
    assert "longer than" in docs.query_table(slow)["error"]
    monkeypatch.setattr(doc_tables, "TIME_LIMIT_S", 3.0)
    out = docs.query_table("SELECT * FROM fleet_register_trucks, fleet_register_staff")
    assert len(out["rows"]) <= doc_tables.MAX_ROWS and out["truncated"]


def test_numbers_read_like_people_write_them():
    assert doc_tables.number("1,234,500") == 1234500 and doc_tables.number("PHP 1,900") == 1900
    assert doc_tables.number("12.5%") == 12.5 and doc_tables.number("2026-03-01") is None


def test_a_large_csv_streams_into_sql_and_only_a_sample_is_searched(tmp_path, monkeypatch):
    from servers import documents

    monkeypatch.setenv("ME3_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(documents, "LARGE_CSV_BYTES", 1_000)
    monkeypatch.setattr(documents, "CSV_SAMPLE_ROWS", 50)
    big = tmp_path / "trips.csv"
    big.write_text("hub,trucks\n" + "".join(f"{'Cebu' if i % 2 else 'Iloilo'},{i}\n" for i in range(5000)) + "Davao,n/a\n")
    units = documents.extract_units(big)
    table = units[0].tables[0]
    assert table.source == str(big) and table.row_count == 5001 and len(table.rows) == 50
    assert "5,001 rows" in units[1].text and "query_table" in units[1].text
    chunks = list(doc_index.unit_chunks(big, units))
    assert not any("trucks: 4999" in c for _, _, c in chunks) and any("query_table" in c for _, _, c in chunks)
    doc_tables.write_file(big, units[0].tables)
    out = doc_tables.query("SELECT count(*), sum(trucks) FROM trips", lambda p: True)
    assert out["rows"] == [[5001, sum(range(5000))]]  # the stray "n/a" stays as text, not a lost row


def test_replace_archives_the_old_folder_and_its_entries_go(data):
    """A new zip with --replace: the practice files move to data/archive and leave the index (Dec 4)."""
    folder = data / "documents" / "me4"
    assert doc_index.fast_pass([folder])["total_files"] > 1
    moved = doc_index.archive_folder(folder)
    assert moved.parent == data / "archive" and moved.name.startswith("documents_me4_") and not folder.exists()
    new = data / "new.zip"
    new.write_bytes(make_zip({"me4/notes.md": b"the demo set"}))
    assert doc_index.unzip(new, folder) == 1
    result = doc_index.fast_pass([folder])
    assert result["total_files"] == 1
    assert any(moved.rglob("*.pdf"))  # nothing deleted


# Fixes from the demo-set run (Dec 4)

def test_a_short_matching_line_brings_the_value_under_it():
    """An org chart puts the title on one line and the name on the next."""
    from servers.tasks.docs.server import snippet

    chart = "Organizational Chart\nChancellor\nDr. Amara V. Reyes - Ph.D. (MIT)\nDean, School of Engineering\nDr. Omar N. Villanueva"
    assert "Amara" in snippet(chart, {"chancellor"})
    rows = "\n".join(f"SKU-{i},Product {i} with a long descriptive name,Beverages,{i}.50,in stock" for i in range(30))
    assert snippet(rows, {"sku"}).count("\n") < 10  # long rows stand alone and fill the budget


def test_a_total_row_stays_out_of_sql():
    from servers.documents import as_table

    t = as_table("table 1", [["Island", "Branches"], ["Luzon", "48"], ["Visayas", "26"], ["TOTAL", "74"]])
    assert t.rows == [["Luzon", "48"], ["Visayas", "26"]]
    kpis = as_table("sheet Dashboard", [["k", "v"], ["Total SKUs", "1555"], ["Grand total:", "9"]])
    assert kpis.rows == [["Total SKUs", "1555"]]  # a named figure is data, a bare total is not


def test_rebuild_indexes_every_folder_again(data, monkeypatch):
    """--rebuild empties the whole index, so it must not leave other agents' folders out (Dec 4)."""
    import sys

    other = data / "documents" / "customers"
    other.mkdir(parents=True)
    (other / "list.md").write_text("Mayon Builders is managed by Ana Cruz.")
    monkeypatch.setattr(sys, "argv", ["doc_index", "--name", "me4", "--rebuild"])
    doc_index.main()
    with doc_index.opened() as db:
        paths = {r[0] for r in db.execute("SELECT DISTINCT path FROM chunks")}
    assert any("customers/list.md" in p for p in paths) and any("/me4/" in p for p in paths)


# A LIMIT that hides a tie, and export_table (ADR-059)

TIED = "WITH t(name, sold) AS (VALUES ('a', 173), ('b', 173), ('c', 167)) SELECT name, sold FROM t ORDER BY sold DESC"


def test_a_limit_that_hides_a_tie_is_flagged(data):
    """Dec 4: "ORDER BY units_sold_30d DESC LIMIT 1" named one best seller of two."""
    docs.list_tables()
    one = docs.query_table(TIED + " LIMIT 1")
    assert one["rows"] == [["a", 173]] and not one["truncated"]
    assert one["tie_at_limit"]["column"] == "sold" and "WHERE sold = 173" in one["tie_at_limit"]["note"]
    two = docs.query_table(TIED + " LIMIT 2")
    assert len(two["rows"]) == 2 and "tie_at_limit" not in two
    assert "tie_at_limit" not in docs.query_table(TIED)


def test_export_table_writes_a_page_data_file_in_scope(data, monkeypatch):
    from servers.tasks.workspace import server as ws

    docs.list_tables()
    out = ws.export_table("SELECT * FROM fleet_register_trucks", "site/data.js", variable="TRUCKS")
    assert out["rows"] == 120 and not out["truncated"] and out["sources"][0]["path"] == "fleet_register.xlsx"
    text = (data / "workspace" / "site" / "data.js").read_text()
    assert text.startswith("// Exported from the documents: fleet_register.xlsx sheet trucks")
    rows = json.loads(text.split("const TRUCKS = ", 1)[1].rstrip().removesuffix(";"))
    assert len(rows) == 120 and set(rows[0]) == set(out["columns"])
    assert ws.export_table("SELECT 1 AS a", "site/a.json")["rows"] == 1
    assert "error" in ws.export_table("SELECT 1", "site/a.txt")
    assert "error" in ws.export_table("SELECT 1", "../escape.js")
    assert "only a SELECT" in ws.export_table("DELETE FROM fleet_register_trucks", "site/x.js")["error"]
    other = data / "documents" / "other"
    other.mkdir()
    (other / "secret.csv").write_text("a,b\n1,2\n")
    monkeypatch.delenv("ME3_DOC_SCOPE")
    docs.index_documents()
    monkeypatch.setenv("ME3_DOC_SCOPE", "me4")
    assert "not in this agent" in ws.export_table("SELECT * FROM secret", "site/s.js")["error"]


def test_export_table_writes_csv_and_a_workbook_with_one_sheet_per_table(data):
    """Dec 5: "export the tables to Sheets" ended as JSON files and a placeholder command (ADR-062)."""
    import csv

    from openpyxl import load_workbook

    from servers.tasks.workspace import server as ws

    docs.list_tables()
    out = ws.export_table("SELECT * FROM fleet_register_trucks", "site/trucks.csv")
    assert out["rows"] == 120 and "use" not in out
    with open(data / "workspace" / "site" / "trucks.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    assert rows[0] == out["columns"] and len(rows) == 121
    first = ws.export_table("SELECT * FROM fleet_register_trucks", "site/tables.xlsx", sheet="Trucks")
    assert first["sheet"] == "Trucks"
    ws.export_table("SELECT 'x' AS a, 2 AS b", "site/tables.xlsx", sheet="Small")
    again = ws.export_table("SELECT '=1+1' AS a, 3 AS b", "site/tables.xlsx", sheet="Small")
    assert "previous_version" in again
    book = load_workbook(data / "workspace" / "site" / "tables.xlsx")
    assert book.sheetnames == ["Trucks", "Small"]
    trucks = book["Trucks"]
    assert trucks.max_row == 121 and trucks.freeze_panes == "A2" and trucks.auto_filter.ref.startswith("A1:")
    assert trucks["A1"].font.bold
    small = book["Small"]
    assert [c.value for c in small[2]] == ["'=1+1", 3]  # replaced, and text never runs as a formula
    assert "error" in ws.export_table("SELECT 1", "site/t.xlsx", sheet="bad/name")
    assert "error" in ws.export_table("SELECT 1", "site/t.txt")
