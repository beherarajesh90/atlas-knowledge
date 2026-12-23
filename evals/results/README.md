# Evaluation results

| File | What it measures |
|---|---|
| `v1-phase2-baseline.json` | Retrieval only (BM25, vector, fused) on the 8-case v1 set. Every configuration is near the ceiling, so it says little beyond "no permission leaks". |
| `v2-answers-qwen3.5-4b.json`, `...-4b-run2.json` | Full answers on the 51-case v2 set, model `qwen3.5:4b`, prompt `answer-2`, similarity gate 0.80, two runs. A first run (not kept) before the last code changes passed 24 of the 25 reporting cases. |
| `v2-answers-qwen3-8b.json`, `...-8b-run2.json` | The same with `qwen3:8b`, two runs. |
| `v2-answers-<model>.json` | One run each for the hosted models in the table below, through OpenRouter. |

## Hosted models through OpenRouter (one run each, same 51 cases)

| Model | Price in / out per million tokens | Reporting cases passed | Median time | About cost per 1,000 questions* |
|---|---|---|---|---|
| mistralai/mistral-small-3.2-24b-instruct | $0.075 / $0.20 | 25 of 25 | 1.1 s | $0.04 |
| deepseek/deepseek-v3.2 | $0.26 / $0.38 | 25 of 25 | 1.4 s | $0.12 |
| google/gemini-3-flash-preview | $0.50 / $3.00 | 25 of 25 | 1.4 s | $0.28 |
| openai/gpt-5.4-mini | $0.75 / $4.50 | 25 of 25 | 0.9 s | $0.41 |
| qwen/qwen3-30b-a3b-instruct-2507 | $0.10 / $0.30 | 24 of 25 | 1.0 s | $0.06 |
| openai/gpt-oss-120b | $0.09 / $0.36 | 25 of 25 | 0.9 s | $0.08 (it writes about 5 times more output tokens, mostly hidden reasoning) |

\* The evaluation's passages are short (about 450 prompt tokens per question). A real workspace sends fuller context, so multiply by up to about 6. No restricted text leaked from any model. Prices were read from OpenRouter on 2026-12-23. `z-ai/glm-4.7-flash` was started and stopped before it finished, so it has no score.

Five models tie at 25 of 25, so this evaluation cannot rank them. With a tie, the cheapest wins, and that is Mistral Small 3.2 at roughly a tenth of GPT-5.4 mini's cost and half of GPT-OSS's.

Correction: the first scoring wrongly gave GPT-OSS 20 of 25. It writes non-breaking hyphens and narrow spaces ("PO\u201117"), which the string check did not match. The check now normalises those, and every saved run was rescored from its stored answers (`--rescore`); only GPT-OSS changed. `semantic-sick-note` now also accepts "three" for 3. The same check guards the leak test, so a restricted word written with odd characters would also have slipped through before; none did in the saved answers. The local `qwen3.5:4b` scored the same for nothing but electricity, so a machine with a GPU does not need a hosted model for this task. The whole set cost about $0.05 to run on OpenRouter.

## Local models: answer results, held-out `report` cases (25)

| | qwen3.5:4b | qwen3:8b |
|---|---|---|
| Passed | 24, 25, 25 of 25 in three runs | 22 of 25 in both runs |
| Declined a question it should have answered | 0 | 1 (both runs) |
| Answered a question it should have declined | 0 | 1 (both runs) |
| Cited a document that contains the answer | 100% | 100% |
| Restricted text or document in the reply | 0 | 0 |
| Median / 95th percentile time for a full answer | 0.6 to 0.7 s / 1.0 s | 1.5 to 1.8 s / 3.2 to 4.3 s |

The whole 51-case run took 42 seconds on the 4B model and 126 seconds on the 8B model, on an RTX 3060 laptop GPU with 6 GB of memory.

## The failures

`qwen3.5:4b`: in the first run only, for "until when can carried-over leave be used, and how many days carry over?" it quoted the leave policy and missed that the handbook summary says something different. It passed the same case in the next two runs. Code changed between the first run and the later ones, so this does not measure run-to-run noise on its own, but treat one run as one sample.

`qwen3:8b`: answered "what should I do first in a security incident?" with release rollback steps from an unrelated document (not a leak, but not an answer); declined to give the CFO salary band to a user who may read it; answered the meal limit when the follow-up asked about hotels.

## How to read these numbers

Twenty-five cases is a small sample. A difference of two cases is not evidence that one model is better. The 8B model's three misses repeated in both runs, so they are not noise. The honest summary is that nothing here justifies a model three times slower, and that both models decline unanswerable and restricted questions well. Most cases are short, direct questions, and a hard case or two decide the score. The checks are string and citation tests, so a correct answer worded differently ("three" for "3") can count as a miss; the figures are lower bounds. The 26 calibration cases were used to set the similarity gate and are reported separately in the JSON files.

The similarity gate is weak. Answerable and unanswerable questions overlapped in score (0.82 to 0.97 against 0.73 to 0.85), so the gate only stops clearly unrelated questions, and the model does most of the declining. See ADR 0012.
