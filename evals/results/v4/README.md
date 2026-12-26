# Results on v4

Retrieval only, tuning half (87 answerable questions), Qdrant, `BAAI/bge-small-en-v1.5`. The number is evidence recall in context: every needed passage is among those that would be sent to the model. The rules for keeping a change are in `docs/design/0.3.2-quality.md`. The report half has not been run.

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
