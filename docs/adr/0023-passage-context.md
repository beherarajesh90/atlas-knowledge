# 0023: What the model is shown around a passage

Status: accepted (version 0.3.3). The plan and rules are in `docs/design/0.3.3-context.md`; the numbers are in `evals/results/v5/README.md`.

## Context

A passage often doesn't say whom it applies to. "A laptop is replaced every 33 months" sits in a document whose first line names the country, and the model declined or listed every country's figure.

## Decision

On by default:

- The document's first 200 characters are shown above each of its passages, marked as the start of the document, and added to what search and the reranker read.
- The passage before and after a chosen one, under the same heading, is shown with it. Table blocks are left alone, since each already has its column names.
- One document may supply five passages, up from three.

The passage a person sees and a citation opens is still the one search found. What the model read travels beside it in the `context` field. The extra text comes from the same document version, so the permission check that passed for the passage covers it. Picture descriptions are a model's words, so they are never used as an opening or a neighbour.

Passages that touch are merged into one source and keep the higher-ranked one's citation, so a passage search found can be missing from the source list although the model read it.

Not kept: grouping by document, showing the rewritten follow-up, and a model-written sentence per passage. The sentence did no better on retrieval than the free line, and it would have put model-written text from an untrusted document into the index and needed a provider call for every passage.

## What is given up

- Prompts are longer: neighbouring passages can double the passage budget to about 5,600 estimated tokens, plus the openings. The local profile's 8,192-token window should hold that with a short history; it wasn't measured.
- A figure the model took from a neighbouring passage is not in the passage its citation opens.
- Existing installations need `python -m atlas.reindex` for the search line to reach old documents.
- Long tables retrieved worse with the final settings than with 0.3.2 (16 of 16 to 13 of 16 on the held-back half). Which change did it wasn't isolated.
- Where several similar rules sit close together, the model often lists all their figures as a disagreement. 4 of 12 such held-back questions pass.
- The first 200 characters are only useful when a document says up front what it is about.
