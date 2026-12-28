# 0026: Collections are labels, and scoped searches scan

Status: accepted (version 0.5.1). The behaviour is described in `docs/design/0.5.1-collections.md`.

## Context

A question across everything a person can read picks up passages from unrelated areas. People wanted to ask within some documents, or within one. Grouping documents is also the obvious place for a permission feature to creep in.

## Decision

A collection is a label. It grants nothing and takes nothing away. When a question or search names collections or a document, the API turns that into a list of document ids in Postgres at that moment and hands the list to the search index as a filter beside the caller's principals. Postgres applies it again, with the usual access check, before anything is returned.

Storing collection ids in the index was the alternative. Every tagging change would have rewritten chunks, and the index would be wrong until it caught up. Filtering results after the search was the other, and it returns nothing when the nearest passages are all outside the scope.

A search limited to documents compares the question with every passage in them, on Qdrant and on OpenSearch, and doesn't walk the vector graph. A search with no limit works as before.

## Why scoped searches scan

Both engines were measured on the 100,000-chunk benchmark: scopes of 1 to 3,000 documents, picked at random or from one topic, with half the questions for a topic scope about something else, and three kinds of caller. That is 36 cases for each engine. The rule, written down first, was that recall@10 below 0.95 in any case gets fixed before release.

Walking the graph, the worst case on both was a topic scope of 3,000 documents for a caller who can read everything: 0.9125 on Qdrant and 0.909 on OpenSearch. OpenSearch was also under the line in three other cases. Scanning, Qdrant found all of the true top 10 in all 36 cases, with a median of 28 ms at worst (the graph's worst was 47 ms).

Scanning, OpenSearch also found all of it in all 36 cases. Its worst median was 37 ms, where the graph took about 10 ms for the same broad scopes, so there the scan is paid for in time.

The runs are in `evals/results/benchmark/*-100k-scoped-*.json`.

## What is given up

- A scan costs more the more passages the scope holds. It was measured up to about 71,000 passages, one query at a time on a shared laptop. Bigger corpora and concurrent load weren't measured, and a very large tenant may want the graph back above some size.
- The list of document ids travels to the engine with every search. Lists longer than 3,000 weren't measured.
- A collection's name is visible to everyone who can read one of its documents, and admins and knowledge managers see every name. The threat model says so, and the screens warn before tagging.
- No nesting, no collection-wide sharing, and no scope that mixes collections with single documents.
