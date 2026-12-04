# ADR-054: Measure a reranker before adding one

Status: accepted, Dec 2, 2026 (Quiel). The bench is built. The trial is paused (Quiel, Dec 3): the Voyage key works, but the account has no payment method and its first call was refused with a rate limit. BM25 stays. Sources at the end.

## Context

ADR-052 gave every chunk its page, slide, or sheet. Retrieval on the 70 practice and public questions that have a gold place (Dec 2, BM25 on SQLite FTS5, the question as the query, the me4 scope):

| Measure | Right file | Right file and place |
| --- | --- | --- |
| Top 1 | 58 / 70 | 32 / 70 |
| Top 5 (what the agent sees) | 60 / 70 | 51 / 70 |
| Top 10 | 60 / 70 | 56 / 70 |
| Anywhere in the top 40 chunks | | 59 / 70 |

Keeping one hit per page changed nothing in the top 5.

A reranker reorders candidates and cannot add new ones. The most it can do here is lift the top 5 from 51 to 59, and the top hit from 32 to 59.

The other 11 questions never reach the top 40. They need different words, such as "title page" for "where was it printed", and that is prompt and query work, not reranking.

On the Dec 2 live rerun the agent reached the right document in 94.5 percent of questions. Its remaining misses came mostly from tables, the prompt, and scans, not from ranking. So a reranker is a small, uncertain gain on a voice path, where every 100 ms counts.

Quiel approved a reranker provider for the practice corpus on Nov 25, under ledger caps.

## Decision

Run one measured trial. Adopt a reranker only if it clears a bar set in advance.

1. **Bench (free part).** A new `bench/retrieval_bench.py`:
   - takes the top 40 BM25 chunks for each gold question;
   - scores the right file and place at 1 and 5;
   - prints p50 and p90 time per query.
   It runs with no reranker at no cost. It also becomes a regression check for search.
2. **Trial (paid part, after Quiel creates the key).** The same 70 queries go through **Voyage rerank-2.5**, 40 candidates each, with the 1,600 character chunks.
   - That is about 16,000 tokens a query and 1.1 million in all: about $0.06 at $0.05 per million tokens.
   - rerank-2.5-lite runs alongside at about $0.02.
   - Calls go through `bench/cost_ledger.py` under a new provider `voyage` with a $1.00 daily cap.
3. **The bar.** Adopt a reranker in the docs server only if all three hold:
   - the right place in the top 5 rises from 51 to at least 56 of 70;
   - p50 added time from the Pi's network is under 300 ms;
   - the top hit rises by at least 8.
   Otherwise BM25 stays, and the result is recorded here.
4. **If adopted.**
   - `local_search` takes 40 candidates, reranks them, and returns the top 5.
   - When the `rerank` stage is off, the cap is reached, or the network is down, it falls back to BM25 order.
   - The stage is `rerank: off | voyage` in `tool_stages`, off by default.

## Alternatives

- **Cohere Rerank.** About $0.002 a search for up to 100 documents (listed for Rerank 3.5; Rerank 4 prices vary by source). That is about 30 times Voyage at 40 candidates. Latency is similar, about 0.2 to 0.6 s. Kept as the second choice if Voyage fails the bar on quality.
- **Haiku as reranker.** Forty snippets are about 6,000 tokens, about $0.0006 a query, but a second LLM call adds about a second before the answer starts. Rejected for the voice path.
- **A local cross-encoder on the Pi.** It breaks the rule that only VAD, Smart Turn, and audio run locally, and it is slow on the Pi's CPU. Rejected.
- **Embeddings and hybrid search.** Same local-compute rule. A hosted embedding API adds an index step to ingest, for a 1 GB zip on the day. Recent results also show BM25 holding up at scale. Rejected for now.
- **Return more hits to the agent (top 10).** It is free and lifts the right place from 51 to 56. But it doubles the snippet tokens on every search turn, and the model must still pick. This is the baseline the reranker must beat, and the bench measures it too.

## Consequences

- Nothing changes on the voice path unless the trial clears the bar.
- The retrieval bench stays either way, as a free check on search quality after any ingest or query change.
- One more provider account, key, and cap, if adopted.

## As built (Dec 2, 2026)

- `bench/retrieval_bench.py` scores file and place at 1, 5, 10, and 40, with p50 and p90 time. `--misses` lists the questions with no right place in the top 5. `--rerank voyage` runs the trial and refuses without `ME3_LIVE=1`, a key, and a price in `providers.yaml`.
- **Model change.** Voyage's own pages (checked Dec 2) now list **rerank-3** and **rerank-3-lite** as current, at the same $0.05 and $0.02 per million tokens, with the first 200 million tokens free per account. rerank-2.5 has moved to the older models with no free tokens. The trial uses rerank-3 and rerank-3-lite. The ledger still counts their tokens at the listed price, so the cap holds even if the free tokens run out.
- Endpoint: `POST https://api.voyageai.com/v1/rerank`, bearer key, up to 1,000 documents and 600,000 total tokens a call. Forty 1,600 character chunks are far inside that.
- **Baseline today.** On the rebuilt index (schema 3, with 850 scan pages still waiting for vision after the rebuild), the bench gives place@1 25, place@5 43, place@10 51, and place@40 55 of 70, at 3.4 ms p50. That is below the table above because the scan answers have no text yet. The bar is measured against a fresh baseline once the vision pass has finished, not against these numbers.
- **Baseline after vision (Dec 2, all 910 pages read):** place@1 32, place@5 51, place@10 56, place@40 59 of 70, the same as the table above. The bar stands as written.
  - Ten of the misses are the `csv_agg` questions. No chunk holds a sum, so search never finds them, and since ADR-053 the agent answers them with `query_table` instead.
  - Leaving those ten out, the right place is in the top 5 for 51 of 60. Most of the rest are public report pages ranked 6 to 11, which is the reranker's best case.
- **Trial paused, Dec 3.**
  - Quiel added a Voyage key. The first rerank call came back `429 Too Many Requests`, so nothing was spent and the ledger recorded nothing.
  - Voyage's rate-limit page gives limits only from Tier 1, which starts when a payment method is added (rerank-3: 2M tokens and 2,000 requests a minute). The 200M free tokens still apply after that. Each trial call sends about 16,000 tokens.
  - The BM25 baseline on the practice corpus the same day was place@1 42, place@5 64, place@10 69 of 70, well above the 51 the bar was written against. Why it rose has not been checked. If the trial resumes, the bar keeps its gains over the day's baseline (+5 at place@5, +8 at place@1), which today means 69 and 50.
  - Quiel paused the trial. BM25 stays, and `--rerank voyage` stays in the bench for a later run.
- **Stop words, Dec 3.** `local_search` and the bench now share `doc_index.match_query`, which drops question words (what, the, does, according, ...) unless nothing else is left. On the same 70 questions: place@1 45 (was 42), file@1 69 (was 68), place@5 65 (was 64), place@10 69 (same). Seven questions moved up and two moved down by one or two places. No spend. A second local idea, putting chunks that hold more distinct question words first, lost ground (place@5 59) and was dropped. A third, leaving running page headers out of the index (lines on 60 percent or more of a document's pages, digits ignored), was tried on 74 questions: place@1 49 (was 47), place@5 68 (same), place@10 72 (was 73), and one World Bank question fell from 6th to 15th. Not worth re-indexing every corpus for, so it was dropped.
- **One hit per page, Dec 3.** A live ME4 run (ADR-056) missed a question because the agent's own search words returned five chunks from two pages of one report. `local_search` now reads four times as many candidates and keeps the first hit for each page, slide, or sheet; chunks with no place (markdown) are all kept. On the 74 gold questions: place@5 69 (was 68), place@10 73 (same), place@1 47 (same), and the top 5 hold 2.0 files on average instead of 1.7. Capping hits per file as well lost ground (place@5 65 to 67) and was dropped. Search time stays about 4 ms.

## Sources

- Voyage AI rerank API and pricing, checked Dec 2, 2026: https://docs.voyageai.com/reference/reranker-api and https://docs.voyageai.com/docs/pricing
- Earlier rerank-2.5 pricing, $0.05 per million tokens, lite $0.02: https://modelpricewatch.com/models/voyage-rerank-2-5/ and https://www.developersdigest.tech/models/rerankers/voyage-ai (recheck on Voyage's own pricing page before the trial).
- Cohere Rerank prices and what counts as a search: https://openrouter.ai/cohere/rerank-v3.5 and https://llmversus.com/blog/cohere-rerank-guide
- Reranker latency comparison: https://ianas.fr/en/blog/2026/06/07/reranker-comparatif-cohere-bge-jina-voyage/
- Voyage rate limits and tiers, checked Dec 3, 2026: https://docs.voyageai.com/docs/rate-limits
- Retrieval figures: computed Dec 2, 2026 on `data/me4_eval` with `bench.me4_eval` gold questions.
