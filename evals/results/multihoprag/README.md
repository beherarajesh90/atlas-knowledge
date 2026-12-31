# Retrieval on MultiHopRAG

The project's own evaluation sets are small and were written by the same hand as the code. This run uses a public one that wasn't: 609 news articles and 2,556 questions, where each answerable question needs sentences from two to four articles. Only search was measured. No answers were written or graded.

The data is [MultiHopRAG](https://huggingface.co/datasets/yixuantt/MultiHopRAG) by Yixuan Tang and Yi Yang, licensed ODC-BY ("MultiHop-RAG: Benchmarking Retrieval-Augmented Generation for Multi-Hop Queries", arXiv:2401.15391). The articles and questions aren't copied into this repository. `calibration.json` holds totals only.

## Results

These are from the calibration half: 1,128 answerable questions and 151 with no answer in the articles. The other 1,277 have not been run.

Finding the right articles, as the share of needed articles in the top 5:

| Search | recall@5 |
|---|---|
| Keyword (BM25) | 0.761 |
| Keyword and meaning fused (what the app uses, before reranking) | 0.712 |
| Meaning (vector) | 0.611 |

Getting the sentences to the model. "All" is the share of questions where every needed sentence was in the text chosen for the model:

| Run | Passages | Token budget | Reranker | All | Single sentences |
|---|---|---|---|---|---|
| `default` | 8 | 2,800 | no | 0.199 | 0.468 |
| `default-reranked` (the Docker Compose defaults) | 8 | 2,800 | yes | 0.199 | 0.456 |
| `double` | 16 | 5,600 | no | 0.369 | 0.611 |
| `double-reranked` | 16 | 5,600 | yes | 0.384 | 0.620 |
| `quadruple` | 30 | 11,200 | no | 0.548 | 0.766 |

`double` also takes 24 search results instead of 12, and `quadruple` takes 50. The reranked runs take 24.

The budget counts the chosen passages only, at three characters to a token. Neighbouring passages can then fill up to twice the budget, and document openings come on top, so the model reads more than the number in the table. `quadruple` probably wouldn't fit the local model's default window of 8,192 tokens.

## What it says

At the default settings Atlas gives the model everything it needs for one of these questions in five. In 614 of the 903 questions that fell short, search had found every needed sentence, and the limits on results, passages or budget dropped some. With four times the token budget, a little over one question in two gets everything. These runs change the number of passages, the token budget and the number of search results together, so they don't say which of the three matters most.

More room also means a longer and costlier prompt, and whether the answers improve hasn't been measured. The defaults are unchanged.

For the other 289, about one question in four, at least one needed sentence isn't among the search candidates at all (each search returns 50). Extra room fixes almost none of those: 4 of them with `quadruple`.

The reranker made little difference. At the default budget it gained 65 questions and lost 65, though that pair also differs in search results (12 against 24). With twice the budget and 24 results in both, it gained 48 and lost 31. It took about 1.4 to 1.6 seconds per question on a laptop CPU.

Keyword search finds more of the needed articles than the fused search. Why hasn't been tested.

The similarity cut-off (0.75) stopped none of the 151 unanswerable questions, so declining them is left to the model.

## Limits

The converter puts each article's headline, source, date and category above its text, because nearly every question names a publication. The first 200 characters of a document are indexed with every one of its passages, so the headline and source reach all of them and help both kinds of search. The set has no permissions, so the zero under `permission_leaks` says nothing. All 6,084 evidence references (981 different sentences) were checked to sit whole inside one of the 7,424 passages, so no miss comes from splitting.

## Running it

Download `corpus.json` and `MultiHopRAG.json` to a folder outside the repository, start Qdrant (`docker compose up -d qdrant`, with `.env` set up as in the root README), and from `apps/api`:

```
python -m atlas.evaluation.multihoprag <download folder> <output folder>/multihoprag-v1
python -m atlas.evaluation.retrieval_run --dataset <output folder>/multihoprag-v1 \
    --backend qdrant --opening-chars 200 --neighbours --out <result file>
```

Add `--rerank` for the reranked runs. The other settings are environment variables: `ATLAS_ANSWER_MAX_PASSAGES`, `ATLAS_ANSWER_CONTEXT_TOKENS`, and `ATLAS_SEARCH_HITS` (`ATLAS_RERANK_HITS` with the reranker). Commands run from `apps/api` don't read the root `.env`, so export `ATLAS_QDRANT_API_KEY` if you set one there. The single-sentence and missed-question counts come from the per-question rows in the result file.
