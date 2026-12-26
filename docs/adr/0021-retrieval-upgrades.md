# 0021: Which retrieval upgrades are kept

Status: accepted (version 0.3.2). The plan and the rules fixed before measuring are in `docs/design/0.3.2-quality.md`; the numbers are in `evals/results/v4/README.md`.

## Context

The older evaluation sets were at the ceiling, so a new one (v4) was written first: near-duplicate documents, passages that need their heading, follow-ups, two-document questions, long documents and PDF tables. Half of it was held back and run once. An upgrade had to win three more questions than it lost on the other half, win twice as many as it lost, and return nothing the caller may not see.

## Decision

Kept, on by default in Docker Compose:

- A fix to the duplicate check, which dropped passages that only read alike. A bug, so it was not subject to the rule.
- PDF running headers and footers kept once, and tables cut into blocks that repeat their column names.
- A small cross-encoder reranker (`Xenova/ms-marco-MiniLM-L-6-v2`), after the permission check, its order combined with search's by reciprocal rank fusion, over 24 results.
- Follow-up questions rewritten by the answering model before search.

On the held-back half, the share of questions where every needed passage reaches the model went from 0.753 to 0.876, measured before the line-break fix below. Without the reranker it is 0.820, and without rewriting 0.820. No run returned a forbidden passage. With the final pipeline and a hosted model, 80 of 97 held-back questions passed the answer checks and a second model found 73 of 74 answers supported by their passages.

Also kept: passages keep their line breaks. Answer testing showed tables arriving as one long line; with the fix, tuning-half table answers went from 7 to 8 of 12, and retrieval on that half did not change.

Deferred: contextual retrieval, and parent and child passages with a sweep over passage count. After the three upgrades the tuning half had three missed questions left, too few for either to show anything. They need harder questions in a new set, with its own held-back half. Token-based chunk sizes could not be tested: v4's prose sections are short.

## What is given up

- The reranker downloads about 80 MB at the first question, uses about 95 MB of memory and takes up to about 0.9 seconds on 24 long passages on two CPU threads.
- Every follow-up costs one more model call. It was measured with a hosted model only and with one earlier question, while the server sends up to three. It can carry the old subject into a new topic.
- The reranker on its own failed the rule. Combining the two orders was tried after seeing that, so its tuning number flatters it. The held-back half still favours it, 6 questions to 1.
- PDF tables did not improve on the held-back half (0.5 before and after). The limit of three passages per document can leave out the block with the row, now that a long table makes more blocks.
