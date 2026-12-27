# 0024: Research mode

Status: accepted (version 0.4.0). The plan and rules are in `docs/design/0.4.0-research-mode.md`; the numbers are in `evals/results/v6/README.md`.

## Context

Normal mode searches once. A question like "how quickly does the team that looks after Gatekey answer urgent calls?" needs one document to find the team and another to find the figure, and the first search often brings back neither half of the chain. On the held-back v6 chain questions normal mode answered none of 14.

## Decision

A second mode that a person chooses per question, where the server allows it and a workspace admin has turned it on. It is off by default.

After the normal first search, the model may call four tools, one step at a time: search, read around a passage, list document titles, and calculate. The answer is then written by the normal answer path, so citations are checked the same way. The loop is a two-node LangGraph graph with LangSmith tracing forced off. Retrieval is still this project's own code (ADR 0022 holds).

Every tool goes through the same permission-checked queries as search. Membership is checked before each step, and access to everything gathered is checked again before any passage is shown or sent to the model that writes the answer. Everything the model saw is stored as a hidden source, so an old answer and its steps are withheld if the reader later loses any of it.

The limits are 6 tool calls, 60 seconds and 60,000 tokens per question by default, which an admin can change within ceilings the server sets.

## The result

Research mode did not pass. It won 10 of the 28 held-back multi-step questions from normal mode and lost none, but against one wide search with no loop it won 8 and 9 and lost 4 and 5 in two runs, which is not enough by the rule written beforehand. It is better on chains and worse on comparisons across many files, at about twice the time and cost of the wide search.

It is kept, switched off, because it does answer a kind of question the other two mostly can't, and an admin who has such questions can turn it on knowing the figures.

## What was tried and changed

- The hosted model's tool calls often arrive mangled (the name as text, or text after the arguments). The loop repairs what it can name and drops the rest, so a provider is never sent a call it will refuse. Without this half the questions fell back to one search.
- The research prompt asks for one fact per search, and its answer rules say passages may be joined. Both were worded on the tuning half.
- The calculator takes `min` and `max` as well as `+ - * /`, because the model asked for them.
- The lowest token limit an admin can set is 25,000. Lower limits stop before the first tool call.

## What is given up

- A research question costs about seven times a normal one and takes about 7 seconds where normal takes 2.5 (hosted model, small documents).
- 18 more packages, one of which (`langsmith`) can send run contents elsewhere if not forced off.
- The answer's passages are capped, and the first search gives up half its room when later searches find something.
- Comparing many items is weak: six calls can't visit twenty files.
- Text in a document can steer what the model searches for. It can waste the budget; it can't read anything the person asking may not.
- The local model profile is unmeasured for this mode.
- The small LangChain retriever the roadmap suggested was left out.
