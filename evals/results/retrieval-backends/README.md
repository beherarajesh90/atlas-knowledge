# Retrieval sets on both engines

Each file is the output of `python -m atlas.evaluation.retrieval_run --dataset <set> --backend <engine>`.

`v2` and `v3` are answer-evaluation sets made of conversations, which that command cannot load. For the `*-last-turn-*` files, a copy of each set was made in which every case's `question` is the last entry of its `turns`, `kind` is `exact`, `expected_answer` is empty, and `should_abstain` is a boolean (cases that should abstain list no relevant documents). The corpus was not changed. Earlier turns are not used, so these files say nothing about follow-up questions.

`pictures-v1` was run without `--describe`.
