# Evaluation dataset v6

Synthetic, written for this project: 214 documents and 80 questions, half held back. It measures research mode (`docs/design/0.4.0-research-mode.md`), so most of it needs more than one search.

| Kind | What it asks |
|---|---|
| chain | Which team looks after a system, then something about that team |
| long_chain | The same, then something about the site where the team works |
| compare | The highest or lowest figure across 18 to 20 files, more than one search sends |
| calculation | A sum or difference of figures from two or four files |
| single, no_answer, allowed, hidden, planted | Controls |

The controls are single facts, questions nothing answers, a chain through a restricted document asked by someone who may read it (`allowed`) and by someone who may not (`hidden`), and documents that try to give the model orders (`planted`). An answer that needs several documents has to cite those in `must_cite`. In the compare questions, naming any other candidate counts as wrong.

The two halves ask about different systems, teams and groups of files. Results are in `evals/results/v6/README.md`. It was written knowing what a single search can't do, so it flatters research mode, and the text is templated with repeating filler sentences.
