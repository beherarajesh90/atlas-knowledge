# Results on v4

Retrieval only, tuning half (87 answerable questions), Qdrant, `BAAI/bge-small-en-v1.5`. The number is evidence recall in context: every needed passage is among those that would be sent to the model. The rules for keeping a change are in `docs/design/0.3.2-quality.md`. The report half has not been run.

| Step | Recall in context | Questions won / lost | Kept |
|---|---|---|---|
| Baseline | 0.759 | | |
| Duplicate check fixed (a bug, kept whatever it scored) | 0.816 | 5 / 0 | yes |
| PDF running lines kept once and tables cut with their column names | 0.885 | 6 / 0 | yes |

The PDF change moves tables from 6 of 12 to 12 of 12. A first version removed every copy of a repeated header or footer. It scored 0.851 and lost three comparison questions, and it could empty a PDF whose pages all say the same thing, so one copy of each line now stays. No run returned a passage the caller may not see.

Token-based chunk sizes were not tried. The longest section in v4's markdown documents is 173 characters, so no prose passage would change. The set says nothing about how long prose is cut.
