# Results on v5

Answers from `mistralai/mistral-small-3.2-24b-instruct` through the running stack, Qdrant, the reranker and query rewriting on. A question passes when the answer has the expected figure and no one else's, or says it doesn't know when it should. The rules for keeping a change are in `docs/design/0.3.3-context.md`.

## Held-back half

Run once, after all tuning. 96 questions. "0.3.2" is the current code with the four upgrades switched off.

| Settings | Passed | Final against it (won / lost) |
|---|---|---|
| 0.3.2 | 55 | 31 / 3 |
| Final (0.3.3) | 83 | |
| Final, three passages per document | 76 | 9 / 2 |
| Final, without the opening shown | 68 | 19 / 4 |
| Final, without neighbouring passages | 77 | 7 / 1 |
| Final, without the opening in the search index | 77 | 9 / 3 |

No run showed a passage the caller may not see, and none answered a question that has no answer. The final run wrongly said it didn't know on 9% of answerable questions, down from 17%. A second model (`deepseek/deepseek-v3.2`) found 73 of 80 answers supported by their passages. All seven others are long-section questions.

| Kind | 0.3.2 to final |
|---|---|
| Country or audience stated elsewhere in the document | 0 to 18 of 18 |
| Figure whose meaning is in another passage | 0 to 4 of 12 (the judge called 2 of the 4 unsupported) |
| Several places in one document | 6 to 12 of 12 |
| Rows deep in a long table | 14 to 13 of 16 |

Retrieval on the same half, every needed piece among what the model reads: 0.670 with 0.3.2 and 0.943 with the final settings (27 won, 3 lost). Long tables got worse, 16 of 16 to 13 of 16.

## Tuning half

| Change, each on top of the ones kept | Passed of 96 | Won / lost | Kept |
|---|---|---|---|
| Baseline, three runs | 53, 52, 53 | | |
| Five passages from one document, up from three | 61 | 10 / 2 | yes |
| Passages grouped by document | 61 | 0 / 0 | no |
| Rewritten follow-up shown to the model | 61 | 1 / 1 | no |
| Neighbouring passages, tables included | 61 | 7 / 7 | no |
| The document's first 200 characters shown above its passages | 73 | 13 / 1 | yes |
| Neighbouring passages, prose only | 76 | 4 / 1 | yes |
| The same 200 characters in what search indexes | 84 | 10 / 2 | yes |

The rows up to 84 and the v4 figures were measured before a last fix to how neighbouring passages are joined, and 84 before v4's documents shared the index, so 84 against 81 isn't a clean comparison. The held-back one is.

Two candidates were judged on retrieval, and neither is kept: the title and opening added to the search text (0.761, the same as without), and a sentence per passage written by a model (0.750). Without neighbouring passages the final settings scored 81, against 84 with them.

## The older set

v4's tuning half passes 87 of 95 with the final settings, the same as 0.3.2 (5 won, 5 lost), and 89 with neighbouring passages off.

## What these numbers don't show

v5 was written knowing where the pipeline was weak, its text is templated, and every document that states a country does so in its first sentence, which is the best case for showing the opening. Gains on other documents will be smaller. It was measured with one hosted model; the default local model wasn't run.

`compare_answers.py` prints the wins and losses between two runs.
