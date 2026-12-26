# Evaluation dataset v5

Synthetic, written for this project: 94 documents and 192 questions, half held back. It was written after v4 ran out of misses, to show the ways a passage loses its context.

| Kind | What it asks |
|---|---|
| far_scope | A figure whose country or audience is stated in another part of a file with a meaningless name |
| long_prose | A figure sentence worded like its neighbours, so only the text before it says what it limits |
| many_places | Figures from more places in one document than are sent from it |
| long_table | Rows deep in a table that makes more blocks than are sent from one document |
| vague_follow_up | A follow-up that names only the new country |
| topic_change | A new subject straight after a question about a country |
| regional, permission_pair, no_answer | Controls |

Evidence lists everything needed to answer, so a figure without what says whom it is for is a miss. `wrong_values` are figures that belong to someone else: an answer stating one is wrong even if the right one is there too.

It was written knowing where the pipeline is weak, so gains on it overstate what another company's documents would show. The text is templated and the filler sentences repeat. The rules for keeping an upgrade are in `docs/design/0.3.3-context.md`.
