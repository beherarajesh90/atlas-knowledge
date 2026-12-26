# Results on v4

Retrieval only, tuning half (87 answerable questions), Qdrant, `BAAI/bge-small-en-v1.5`. The number is evidence recall in context: every needed passage is among those that would be sent to the model. The rules for keeping a change are in `docs/design/0.3.2-quality.md`. The held-back half is at the end.

| Step | Recall in context | Questions won / lost | Kept |
|---|---|---|---|
| Baseline | 0.759 | | |
| Duplicate check fixed (a bug, kept whatever it scored) | 0.816 | 5 / 0 | yes |
| PDF running lines kept once and tables cut with their column names | 0.885 | 6 / 0 | yes |
| Cross-encoder reranker, 24 results, its order combined with search's | 0.931 | 6 / 2 | yes |
| Follow-ups rewritten to stand alone (`mistralai/mistral-small-3.2-24b-instruct`) | 0.966 | 3 / 0 | yes |

The PDF change moves tables from 6 of 12 to 12 of 12. A first version removed every copy of a repeated header or footer. It scored 0.851 and lost three comparison questions, and it could empty a PDF whose pages all say the same thing, so one copy of each line now stays. No run returned a passage the caller may not see.

The reranker (`Xenova/ms-marco-MiniLM-L-6-v2`) took two tries. Using its order alone did not pass at any size: 12 results won 3 and lost 3, 24 won 7 and lost 5, 40 won 7 and lost 6. Combining its order with search's by reciprocal rank fusion was tried after that, at 12 (2 / 2), 24 (6 / 2) and 40 (6 / 2). Because the combination was picked after seeing those failures, the gain on the tuning half is probably flattering; the report half will tell. Taking 24 results without a reranker changes nothing (0 / 0), so the gain comes from the reranker.

Cost on two CPU threads: about 0.9 seconds to score 24 passages of 1,100 characters and about 95 MB of memory. v4's passages are mostly short, so the times in its result files (under 0.2 s) understate it.

Rewriting takes the follow-ups from 11 of 14 to 14 of 14. That is a narrow pass: only three were missed before, so three wins was the most it could show. The set's follow-ups are formulaic and none changes the subject. In a separate check of six made-up topic changes, the model sometimes carried the old subject into a new question ("Who approves overtime?" became "... for business travel in Japan"). Today's rule of putting the old question in front of a short one does the same. It was measured with a hosted model only; neither Ollama nor LM Studio was running, so how the default local model does, and what it adds to the wait, is unknown.

Token-based chunk sizes were not tried. The longest section in v4's markdown documents is 173 characters, so no prose passage would change. The set says nothing about how long prose is cut.

## The held-back half

Run once, after the rules for it were written into the design. 89 answerable questions.

| Run | Recall in context | In first five | Against the final pipeline |
|---|---|---|---|
| A: before any change (`b0e0f34`) | 0.753 | 0.730 | final wins 16, loses 5 |
| B: final | 0.876 | 0.910 | |
| C: final without the reranker | 0.820 | 0.798 | final wins 6, loses 1 |
| D: final without query rewriting | 0.820 | 0.865 | final wins 6, loses 1 |

No run returned a passage the caller may not see, no rewrite fell back, and the similarity gate stopped no answerable question. The reranker and rewriting both stay on.

The gain is smaller than on the tuning half (0.966), as expected for changes picked there. By kind, A to B: follow-ups 0.56 to 0.94, long documents 0.83 to 1.0, near duplicates 0.75 to 1.0. Semantic paraphrase (0.57) and heading context (0.875) did not move.

PDF tables did not improve: 0.5 before and after, against 12 of 12 on the tuning half. The six misses in B are all the same: the passage with the row is found and then left out by the limit of three passages per document, because a long catalogue now splits into more blocks than that. B lost four table questions that A answered and gained four that A missed. Nothing was tuned after seeing this. The per-document limit is the first thing to test against a new set.

### Answers on the held-back half

Run once, on the final pipeline only, so there is no before and after. `mistralai/mistral-small-3.2-24b-instruct` answered and `deepseek/deepseek-v3.2` judged, both on OpenRouter. File: `report-answers-mistral-small.json`.

| | |
|---|---|
| Passed the string and citation checks | 80 of 97 (tuning half: 87 of 95) |
| Answered a question the documents do not cover | 0 of 8 |
| Declined a question they do cover | 15 of 89 |
| Forbidden text or document shown | 0 |
| Answers the judge found supported by their passages | 73 of 74 |

Two answers were given and were wrong. One (`semantic_paraphrase-09`) listed replacement periods from other documents as a disagreement and never gave Canada's 63 months. The other (`follow_up-28`) answered about annual leave when the follow-up meant sick leave: the rewritten search was right and found the passage, but the answering model is given the vague original question. The judge marked both as supported, and the one answer it flagged had passed the checks. It measures whether an answer follows its passages, not whether it is correct.

By kind: near duplicates 12/12, long documents 12/12, two documents 9/9, two readers 6/6, identifiers 7/7, no answer 8/8, follow-ups 12/16, paraphrase 5/7, PDF tables 6/12, needs the heading 3/8. When a passage does not say which country it is about and the file name does not either, the model often declines; contextual retrieval is one way to address this. v4's evidence for these questions is the figure alone, which is why retrieval scores them higher than answers do.

Tuning-half files: `calibration-answers-mistral-small.json`, `judge_check.py` and `judge-check.txt`. The judge was checked on the tuning half by changing one figure in 25 correct answers to a number that appears in none of their passages. It caught all 25. That is an easy test: a figure swapped for one from a neighbouring passage was not tried, and that is the more likely mistake.

The first tuning-half answer run found a bug that retrieval scoring could not see: passages were joined into one line, so a table reached the model as rows run together. Line breaks are now kept, which took tuning-half table answers from 7 to 8 of 12. Retrieval on the tuning half was the same before and after; the held-back retrieval runs above were made before this fix. Table questions can still be declined when the right block sits among several similar ones, although the model answers from that block alone.
