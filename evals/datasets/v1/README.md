# Evaluation dataset v1

Synthetic and written for this project, so there are no licensing concerns. The fictional company has six short documents across HR, IT, finance and engineering.

The cases cover exact match, semantic match, identifiers, multiple chunks, a superseded document version, questions with no answer, permission boundaries (the same question asked by callers with different groups), and a prompt-injection string embedded in a runbook.

Files: `corpus/` holds the documents, `corpus.json` holds department, allowed groups and status per document, `cases.jsonl` holds one case per line. `relevant_documents` is empty when the right behavior is to abstain. Permission cases assume the caller sees only documents whose allowed groups intersect `caller_groups`.

Superseded documents are not searchable: only a document's current version is indexed. The `outdated-version` case therefore checks that the answer uses the current figure (25 days, not the 20 in the superseded 2024 policy). The superseded file stays in the corpus on purpose, so a system that wrongly indexes it gives the wrong answer here. This case was corrected before any baseline was recorded.

Change the dataset only by adding a new version directory (v2). Results are reported against a dataset version.
