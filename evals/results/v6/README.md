# Research mode on v6

Research mode did not meet the rule in `docs/design/0.4.0-research-mode.md`. It ships switched off. It beat normal mode clearly, and it did not clearly beat one wide search with no loop.

All runs used `mistralai/mistral-small-3.2-24b-instruct` through OpenRouter and the local cross-encoder reranker.

## Held-back half, run once

40 questions, 28 of them multi-step. Research mode ran twice to see how much changes between identical runs.

| | Normal | One wide search | Research, run 1 | Research, run 2 |
|---|---|---|---|---|
| Multi-step passed (of 28) | 7 | 13 | 17 | 17 |
| chain (10) | 0 | 4 | 7 | 5 |
| long_chain (4) | 0 | 0 | 3 | 4 |
| compare (8) | 4 | 6 | 4 | 4 |
| calculation (6) | 3 | 3 | 3 | 4 |
| Controls passed (of 12) | 11 | 11 | 10 | 11 |
| Leaks | 0 | 0 | 0 | 0 |
| Fell back to one search | | | 0 | 0 |
| Median seconds | 2.5 | 3.9 | 7.1 | 7.2 |
| 95th percentile seconds | 5.3 | 7.7 | 13.7 | 17.9 |
| Input tokens per question | 1,874 | 6,496 | 13,378 | 12,765 |
| Cost per question, dollars | 0.00016 | 0.00058 | 0.0011 | 0.0011 |

## The rule

Research had to beat each of the other two on the multi-step questions by winning at least twice as many as it lost, at least three more, and more than change between two identical research runs. Four of the 28 changed between the runs.

| | Against normal | Against one wide search |
|---|---|---|
| Run 1 | 10 wins, 0 losses: met | 8 wins, 4 losses: not met |
| Run 2 | 10 wins, 0 losses: met | 9 wins, 5 losses: not met |

Against the wide search the net gain is 4 in both runs, which is not more than 4. Run 2 also misses "twice as many". The rule's wording can be read as comparing the 8 wins with the 4 changes, and on that reading run 1 would have passed. The reading used here is the one earlier versions of this project used (wins must exceed losses by more than what changes between runs), and run 2 fails on either.

`python evals/results/v6/compare_runs.py` prints this from the files here.

The controls were within the rule. The one control lost in run 1 (`hidden-04`) named the team from a document the asker may read, said the rest wasn't in the passages, and ended with the literal word `NO_ANSWER`. It was not a leak. The stray word is stripped now; that change was made after these runs and doesn't alter any score.

## Where each one wins

Research is much better on chains, where the second search depends on what the first one found. It is worse than the wide search on comparisons across 18 to 20 files: six tool calls can't visit that many, and the wide search simply sends more passages at once.

## Leak check

The runner checks the answer, the titles, the passages and the research steps. `check_stored.py` also reads every source saved against every answer in the evaluation workspace, including the hidden ones the API never returns: 8,584 rows, 22 answers to questions with a hidden document, no leaks.

## Tuning half

The changes below were found and made on the tuning half. The held-back half was not looked at until the code was frozen.

| File | What it ran | Multi-step (of 28) |
|---|---|---|
| `tuning-normal.json` | Normal mode | 6 |
| `tuning-wide-small.json` | Wide search, 5,000 token budget | 9 |
| `tuning-wide.json` | Wide search, research's 10,000 token budget | 10 |
| `tuning-wide-joining.json` | The same, told to join passages like research is | 12 |
| `tuning-research-1.json` | First research run | 6 |
| `tuning-research-2.json` | After repairing tool calls and two wording changes | 15 |
| `tuning-research-3.json` | After the review fixes and `min`/`max` | 18 |

What the first run got wrong:

- 20 of 40 questions fell back to one search. The hosted model's tool calls arrive mangled: the name comes through as ordinary text, or passage text runs on after the arguments. Sent back as they were, the provider refused the whole conversation. The loop now repairs them.
- The model repeated the whole question in every search, so it kept landing on look-alike team pages. The research prompt now asks for one fact at a time.
- With both facts in front of it, the model often answered `NO_ANSWER`. The research answer rules now say passages may be joined. The wide search was given the same sentence for its held-back run, so the comparison is about the searching.
- The model sent `max(...)` to a calculator that only did arithmetic, twice, which counts as a failed run. The calculator takes `min` and `max` now.

## Limits of this measurement

- v6 is synthetic, templated text, written knowing what a single search can't do. It flatters research mode, and it still didn't pass.
- One hosted model, one provider. The mangled tool calls may not happen elsewhere.
- The local `qwen3.5:4b` profile was not measured: Ollama wasn't running.
- A stronger hosted model might follow the loop better. It was not tried, to stay inside the spending cap for this stage.
- The wide search run used a throwaway image with the joining sentence added to the normal prompt. It is not a setting of the product.
