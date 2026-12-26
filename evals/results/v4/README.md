# Results on v4

Retrieval only, tuning half (87 answerable questions), Qdrant, `BAAI/bge-small-en-v1.5`. The number is evidence recall in context: every needed passage is among those that would be sent to the model. The rules for keeping a change are in `docs/design/0.3.2-quality.md`. The report half has not been run.

| Step | Recall in context | Questions won / lost | Kept |
|---|---|---|---|
| Baseline | 0.759 | | |
| Duplicate check fixed (a bug, kept whatever it scored) | 0.816 | 5 / 0 | yes |
| PDF running lines left out and tables cut with their column names | 0.851 | 6 / 3 | yes |

The PDF change moves tables from 6 of 12 to 12 of 12. The three losses are comparisons of two countries' meal limits, where the second policy was already at the edge of what is sent: changing the PDF passages changes the corpus-wide word statistics that keyword ranking uses. No run returned a passage the caller may not see.

Token-based chunk sizes were not tried. The longest section in v4's markdown documents is 173 characters, so no prose passage would change. The set says nothing about how long prose is cut.
