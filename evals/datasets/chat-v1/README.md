# chat-v1

Invented chat, as the Slack connector turns it into documents: one per channel per day. The sources are in `infra/demo/sources/slack-export`, and a test checks that `corpus/` still matches what the connector makes of them.

It is small on purpose and shows that search over chat finds the right day and keeps private channels private. It has 10 questions, so it can't separate two good settings from each other.

```
python -m atlas.evaluation.retrieval_run --dataset evals/datasets/chat-v1
```
