# 0027: Certified answers match exact wording, and replacements follow the reader

Status: accepted (version 0.5.2). The behaviour is described in `docs/design/0.5.2-certified-answers.md`.

## Context

Some questions are asked again and again, and a curator can check one answer once. Documents also go out of date: a new policy is uploaded and the old one keeps being quoted.

Both features can leak or mislead. A stored answer is a copy of document text that outlives the search that produced it. A "this has been replaced" rule can tell someone that a newer document exists when they aren't allowed to know.

## Decisions

A certified answer is served only for its own wording, after lower-casing, collapsing spaces and dropping one closing full stop, question mark or exclamation mark. Matching by embedding similarity was the alternative. "How many days of leave in India" and "in Ireland" sit very close together, and a wrong answer carrying a "Verified" mark is worse than a slower unmarked one. A curator can add up to ten wordings.

It is served to people who can read every passage behind it, checked at the moment of asking. That includes passages the model was shown and didn't cite, because the text may still rest on them. The answer is left out if any of those documents is deleted, replaced by one the reader can read, or past its review date, or if a cited passage has changed. When two certified answers fit the same words, neither is served, even if one of them is stale. So certifying words that already have an answer is refused while that answer holds, and replaces it when it needs review. Two curators who can't read each other's sources can still collide, and a curator who can read both is told.

Deleting a replacement keeps answers certified before the deletion out of service, and doesn't affect ones certified afterwards. Changing the main question of a certified answer makes a new one, as changing its text does.

A replacement takes effect only for people who can read the newer document, and only once it has been processed. Everyone else sees the old document as before, with no label. Hiding the old one from everybody was the alternative, and it would have taken information away from people and told them something had changed.

Replaced documents are excluded inside the search query on all three engines, then again in Postgres. Filtering only the results would have left short or empty pages, since an old version tends to be the closest match for the same words as its replacement.

On Qdrant, a search with exclusions walks the graph more widely (`hnsw_ef` 256, against the usual 100). At the usual width, recall@10 on the 100,000-chunk benchmark fell to 0.93 when whole topics were excluded. The wider search stayed at 0.97 or better in all 32 cases, with p95 under 25 ms on one laptop. The run is `evals/results/benchmark/qdrant-100k-excluded.json`.

## What is given up

- A certified answer helps only people who type the same words. There are no suggestions and no "did you mean".
- A curator has to certify again when a source changes, even if the change doesn't touch the answer's meaning.
- Only the first answer of a conversation can be certified, because a follow-up means nothing on its own.
- A replacement is one direct link. Chains aren't followed: if C replaces B which replaced A, someone who reads A and C but not B still gets A.
- The exclusion recall was measured on Qdrant only. OpenSearch passes the same behaviour tests, and its recall with many exclusions wasn't measured.
