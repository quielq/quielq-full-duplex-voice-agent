# ADR-054: Measure a reranker before adding one

Status: proposed, Dec 2, 2026. Waiting for Quiel's approval. The trial needs a Voyage AI account and key, which Quiel creates. Sources at the end.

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

## Sources

- Voyage AI rerank-2.5 pricing, $0.05 per million tokens, lite $0.02: https://modelpricewatch.com/models/voyage-rerank-2-5/ and https://www.developersdigest.tech/models/rerankers/voyage-ai (recheck on Voyage's own pricing page before the trial).
- Cohere Rerank prices and what counts as a search: https://openrouter.ai/cohere/rerank-v3.5 and https://llmversus.com/blog/cohere-rerank-guide
- Reranker latency comparison: https://ianas.fr/en/blog/2026/06/07/reranker-comparatif-cohere-bge-jina-voyage/
- Retrieval figures: computed Dec 2, 2026 on `data/me4_eval` with `bench.me4_eval` gold questions.
