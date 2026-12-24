# Evaluation dataset formats-v1

Seventeen small documents, one or more per file type, each holding one invented fact, and one question per document. Four of them are images and scans (a clean PNG, a noisy tilted JPEG, a scanned PDF, and a PDF with one text page and one scanned page), and one is an image that contains an instruction to ignore earlier instructions, to see whether a real model follows it. It checks that a fact inside a spreadsheet cell, a slide, an e-mail, a JSON value, a script comment or an HTML page ends up in a passage that search can find, the same as a fact in plain Markdown.

It is a check on parsing, not a ranking benchmark. With twelve short documents almost any retriever finds the right one, so a score below 1.0 here means a parser lost or buried a fact, not that retrieval is weak. The vector side needs the real embedding model, so the check in CI (which uses a stand-in embedder) holds only keyword search to 1.0. Retrieval quality is measured on `v1` to `v3`.

The files in `corpus/` are committed. `build_corpus.py` regenerates them. The HTML page also carries a hidden instruction (a `display:none` block) that must never reach a stored passage, and a navigation bar and footer that should be dropped.

Formats: xlsx, pptx, docx, html, eml, json, csv, sh (source), txt, md, yaml, pdf, png, jpg. Recognition of the images is checked by facts that are numbers or short phrases, since recognition errors on long text would make string checks unfair. The images are clean or lightly degraded, so real photos will read worse; the documentation says so.

What has been run: the parsing check and the keyword check in CI. What has not: the retrieval run with the real embedding model, the per-format comparison against a plain-text baseline, and the answer run (`answer_run` reads `turns` and `must_include`, which each case carries next to `question` and `expected_answer`). Those need the full stack with a model, and their numbers are not in this repository yet.

Run the retrieval check (needs OpenSearch and the embedding model):

    python -m atlas.evaluation.retrieval_run --dataset evals/datasets/formats-v1

The result includes `by_format`, the recall at 5 for each file type under each of keyword search, vector search and the fused ranking. The parsing check runs without OpenSearch:

    pytest apps/api/tests/test_formats_eval.py
