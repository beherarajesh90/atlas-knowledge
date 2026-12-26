# Evaluation dataset v4

Synthetic, written for this project: 151 documents and 192 questions. It exists because retrieval on the older sets is at or near 1.0, so they can't show whether a change helps.

What makes it harder: regional policies that differ in a figure or two, two kinds of which name their country only in the opening lines; long site handbooks with many alike sections; multi-page PDFs with a running header and footer and a table longer than a page; documents that two groups of readers each see their own copy of; follow-up questions; and notes that mention the same subjects and answer nothing.

Scoring is on passages. A question carries its evidence as strings that must appear together in one passage of one document, and counts as found when every piece is among the passages that would be sent to the model. `calibration` is the half used while tuning, `report` is run once at the end. Questions about the same country, site or pair of readers stay in one half.

`build_corpus.py` writes all the files. Changing it makes a new set of numbers. The rules for keeping an upgrade are in `docs/design/0.3.2-quality.md`.

Limits: every markdown section is short (173 characters at most), so the set does not test how long prose is chunked; the same author wrote the documents, the questions and the pipeline; the text is templated, so it is more alike than real documents; and the tables are plain text lines in a simple PDF, easier to read than many real ones.

    python -m atlas.evaluation.retrieval_run --dataset evals/datasets/v4 --out evals/results/v4/<name>.json --compare evals/results/v4/baseline-calibration.json
