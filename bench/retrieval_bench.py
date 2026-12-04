"""Retrieval bench for the ME4 questions (ADR-054): is the right file and place near the top?

For every gold question with a gold file, it takes the top 40 BM25
chunks the docs server would rank, the same query ``local_search`` builds, and scores:

- **file@k:** a gold file is among the first k hits;
- **place@k:** a gold file *and* its page, slide, or sheet is among the first k hits (a gold with
  no place counts any chunk of the file);
- **time:** p50 and p90 milliseconds per query.

With no ``--rerank`` it makes no calls and costs nothing, so it doubles as a regression check for
search after any ingest or query change.

``--rerank voyage`` sends the same 40 candidates to Voyage AI and scores its order instead. That
is the paid trial of ADR-054: it needs ``VOYAGE_API_KEY`` in .env, ``ME3_LIVE=1``, and the
``voyage`` cap in configs/providers.yaml, and every call goes through the cost ledger.

    ME3_DATA_DIR=data/me4_eval uv run python -m bench.retrieval_bench
    ME3_LIVE=1 ME3_DATA_DIR=data/me4_eval uv run --env-file .env python -m bench.retrieval_bench --rerank voyage
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

from bench.cost_ledger import CostLedger, SpendRefused
from bench.me4_eval import GENERATED, PUBLIC, load_questions
from harness.config import load_config
from servers import doc_index
from servers.common import data_dir, documents_dir

CANDIDATES = 40
KS = (1, 5, 10)
PROVIDER = "voyage"
VOYAGE_URL = "https://api.voyageai.com/v1/rerank"


def gold_locs(ref: dict) -> set[str]:
    if ref.get("page"):
        return {f"page {ref['page']}"}
    if ref.get("slide"):
        return {f"slide {ref['slide']}"}
    if ref.get("sheet"):
        return {f"sheet {ref['sheet']}".lower()}
    return set()


def has_gold(q: dict) -> bool:
    return bool(q["refs"])


def bm25(db, question: str, root: Path, n: int = CANDIDATES) -> list[tuple[str, str, str]]:
    """(path, loc, text) for the top n chunks under root, ranked as local_search ranks them."""
    match = doc_index.match_query(question)
    r = str(root.resolve())
    rows = db.execute(
        "SELECT path, loc, text FROM chunks WHERE chunks MATCH ? AND (path = ? OR substr(path, 1, ?) = ?) "
        "ORDER BY bm25(chunks) LIMIT ?",
        (match, r, len(r) + 1, r + os.sep, n * doc_index.SEARCH_POOL),
    ).fetchall()
    return doc_index.one_per_place(rows, lambda h: (h[0], h[1]), n)


def hit_ranks(q: dict, hits: list[tuple[str, str, str]], root: Path) -> tuple[int | None, int | None]:
    """The 1-based rank of the first right file, and of the first right file and place."""
    files = {str((root / r["file"]).resolve()): r for r in q["refs"]}
    first_file = first_place = None
    for i, (path, loc, _) in enumerate(hits, 1):
        ref = files.get(path)
        if ref is None:
            continue
        first_file = first_file or i
        want = gold_locs(ref)
        if not want or (loc or "").lower() in want:
            first_place = first_place or i
    return first_file, first_place


class VoyageRerank:
    """One rerank call per question, under the ledger (ADR-054)."""

    def __init__(self, model: str, price_per_m: float, ledger: CostLedger, key: str):
        self.model, self.price, self.ledger = model, price_per_m, ledger
        self.http = httpx.Client(timeout=10.0, headers={"Authorization": f"Bearer {key}"})
        self.usd = 0.0

    def order(self, query: str, docs: list[str]) -> list[int]:
        self.ledger.authorize(PROVIDER)
        r = self.http.post(VOYAGE_URL, json={"query": query, "documents": docs, "model": self.model})
        r.raise_for_status()
        body = r.json()
        tokens = body["usage"]["total_tokens"]
        usd = tokens * self.price / 1e6
        self.ledger.record(PROVIDER, f"rerank_tokens:{self.model}", tokens, usd)
        self.usd += usd
        return [d["index"] for d in body["data"]]


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else 0.0


def report(name: str, ranks: list[tuple[int | None, int | None]], ms: list[float]) -> dict:
    n = len(ranks)
    out = {"name": name, "questions": n, "p50_ms": round(pct(ms, 0.5), 1), "p90_ms": round(pct(ms, 0.9), 1)}
    for k in KS:
        out[f"file@{k}"] = sum(1 for f, _ in ranks if f and f <= k)
        out[f"place@{k}"] = sum(1 for _, p in ranks if p and p <= k)
    out[f"place@{CANDIDATES}"] = sum(1 for _, p in ranks if p)
    return out


def reranker(model: str) -> VoyageRerank:
    if os.environ.get("ME3_LIVE") != "1":
        sys.exit("--rerank voyage makes paid calls: set ME3_LIVE=1 to run it")
    key = os.environ.get("VOYAGE_API_KEY", "")
    if not key:
        sys.exit("VOYAGE_API_KEY is not set (.env)")
    cfg = load_config("mac")
    prices = cfg.providers["providers"].get(PROVIDER, {}).get("price_per_m_tokens", {})
    if model not in prices:
        sys.exit(f"{model} has no price under providers.{PROVIDER} in configs/providers.yaml, so it is refused")
    ledger = CostLedger.from_providers_config(cfg.providers, data_dir() / "cost_ledger.jsonl")
    return VoyageRerank(model, float(prices[model]), ledger, key)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--folder", default="me4", help="the corpus folder under documents")
    ap.add_argument("--rerank", choices=["voyage"], help="also score a reranker's order (paid)")
    ap.add_argument("--models", default="rerank-3,rerank-3-lite", help="Voyage models to try, comma separated")
    ap.add_argument("--limit", type=int, help="only the first N questions")
    ap.add_argument("--misses", action="store_true", help="list the questions with no right place in the top 5")
    args = ap.parse_args(argv)

    root = documents_dir() / args.folder
    questions = [q for q in load_questions([GENERATED, PUBLIC]) if has_gold(q)][: args.limit]
    rerankers = [reranker(m) for m in args.models.split(",")] if args.rerank else []

    base, base_ms = [], []
    trials: dict[str, tuple[list, list]] = {r.model: ([], []) for r in rerankers}
    misses = []
    with doc_index.opened() as db:
        for q in questions:
            t = time.perf_counter()
            hits = bm25(db, q["question"], root)
            base_ms.append((time.perf_counter() - t) * 1000)
            ranks = hit_ranks(q, hits, root)
            base.append(ranks)
            if not (ranks[1] and ranks[1] <= 5):
                misses.append((q["id"], ranks))
            for r in rerankers:
                t = time.perf_counter()
                try:
                    order = r.order(q["question"], [h[2] for h in hits]) if hits else []
                except SpendRefused as e:
                    sys.exit(f"stopped: {e}")
                trials[r.model][1].append((time.perf_counter() - t) * 1000)
                trials[r.model][0].append(hit_ranks(q, [hits[i] for i in order], root))

    rows = [report("bm25", base, base_ms)] + [report(m, rk, ms) for m, (rk, ms) in trials.items()]
    for row in rows:
        print(json.dumps(row))
    if rerankers:
        print(f"spent ${sum(r.usd for r in rerankers):.4f}")
    if args.misses:
        for qid, (f, p) in misses:
            print(f"miss {qid}: file at {f}, place at {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
