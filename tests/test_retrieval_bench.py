"""The retrieval bench scores ranks right and refuses a paid run without ME3_LIVE (ADR-054)."""

from pathlib import Path

import pytest

from bench import retrieval_bench as rb


def test_ranks_need_the_file_and_its_place(tmp_path: Path):
    q = {"refs": [{"file": "a.pdf", "page": 7}]}
    a = str((tmp_path / "a.pdf").resolve())
    hits = [("x.pdf", "page 7", ""), (a, "page 2", ""), (a, "page 7", "")]
    assert rb.hit_ranks(q, hits, tmp_path) == (2, 3)


def test_a_gold_with_no_place_counts_any_chunk(tmp_path: Path):
    q = {"refs": [{"file": "notes.md"}]}
    assert rb.hit_ranks(q, [(str((tmp_path / "notes.md").resolve()), None, "")], tmp_path) == (1, 1)


def test_report_counts_at_each_cut():
    row = rb.report("bm25", [(1, 1), (3, 6), (None, None)], [1.0, 2.0, 3.0])
    assert (row["file@1"], row["file@5"], row["place@5"], row["place@10"], row["place@40"]) == (1, 2, 1, 2, 2)


def test_voyage_needs_live(monkeypatch):
    monkeypatch.delenv("ME3_LIVE", raising=False)
    with pytest.raises(SystemExit, match="ME3_LIVE"):
        rb.reranker("rerank-3")
