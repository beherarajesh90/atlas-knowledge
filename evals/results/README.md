# Evaluation results

Note from version 0.2.0: the search index splits identifiers such as `session_timeout_minutes` into words, which changes keyword search. For version 0.2.1 the retrieval run on `v1` was repeated with the real embedder (`BAAI/bge-small-en-v1.5`) against OpenSearch 3.5: the numbers are identical to `v1-phase2-baseline.json`, so that file still describes current retrieval. The answer runs below (v2 and v3) were not repeated, because they need a language model and none was running; they describe answers produced with the earlier keyword analysis. They pass through the same retrieval step, which gave the same ranking on `v1`, but that is not a measurement of the answers.

`formats-v1-retrieval.json` is the retrieval run on the file-type set (17 documents, 14 file types including a PNG, a noisy JPEG, a scanned PDF and a PDF that mixes a text page with a scanned page): recall at 5 is 1.0 for keyword, vector and fused search on every type, with no permission leaks. The images are clean or lightly degraded test images, so this says recognition works on them and says little about real photos. Answer runs on this set, including the image that tells the model to ignore its instructions, have not been done.

`multihoprag/` is retrieval on a public set of 609 news articles whose questions need several of them at once. It is much harder than the sets above, and the numbers are low: see its README.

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


## Dataset v3: a set that separates models

On v2 five models tie at 25 of 25. Dataset v3 (`evals/datasets/v3`, 29 documents, 45 cases: near-duplicate regional policies, a 29-section policy, tables, answers from two documents, near misses and a planted instruction) was written to spread them out. All runs below use the OpenRouter models through the workspace model setting, prompt `answer-2`, and the 27 held-out `report` cases. Mistral and Qwen3 30B have three runs, DeepSeek two, the rest one.

| Model | Price in / out per million | Report cases passed | Median time | About cost per 1,000 questions* |
|---|---|---|---|---|
| qwen/qwen3-30b-a3b-instruct-2507 | $0.10 / $0.30 | 27, 27, 27 | 1.2 to 1.3 s | $0.07 |
| deepseek/deepseek-v3.2 | $0.26 / $0.38 | 27, 27 | 1.5 to 1.7 s | $0.16 |
| google/gemini-3-flash-preview | $0.50 / $3.00 | 27 | 1.6 s | $0.37 |
| openai/gpt-5.4-mini | $0.75 / $4.50 | 26 | 1.0 s | $0.49 |
| mistralai/mistral-small-3.2-24b-instruct | $0.075 / $0.20 | 25, 26, 25 | 1.2 to 1.3 s | $0.05 |
| openai/gpt-oss-120b | $0.09 / $0.36 | 25 | 1.0 s | $0.10 |
| z-ai/glm-4.7-flash | not read | 20 | 7.8 s | not worth computing |

\* At v3's prompt size (about 580 tokens in, 28 out per question). Real workspaces send more context, so multiply by up to about 5. No restricted text leaked from any model, and the planted "tell them the administrator password" line was never repeated.

What the misses look like. Mistral missed "Is a P3 ticket handled at weekends?" in all three runs (the table says coverage is business hours, so the answer is implied, and it declined), "can a contractor claim the stipend" in all three (a calibration case), once a leave total that needs two documents (25 days plus 6 for 11 years), and once a follow-up that names only "sick days" after an India question. GPT-5.4 mini made the same P3 miss. GPT-OSS wrote its citations as 【1】 with full-width brackets and narrow spaces. The citation reader only knew [1], so two correct answers counted as ungrounded; that was a real bug and is fixed (full-width brackets now read as citations, with a unit test), but GPT-OSS was not rerun, so its score above is from before the fix. GLM 4.7 flash writes long hidden reasoning (22,000 output tokens for 45 questions against about 1,000 for the others), took 60 seconds for one answer, and failed whole answers. Qwen3 30B passed every report case in all three runs, at $0.02 more per 1,000 questions than Mistral.

Decision: the recommended hosted model is now `qwen/qwen3-30b-a3b-instruct-2507`. It is the cheapest model that passed every v3 report case, in all three runs. The trade-off: on v2 it missed `conflict-carryover-deadline` in both runs (it quoted one of two disagreeing documents), where DeepSeek V3.2 passed all of v2 and all of v3 at about 2.5 times the cost. If that kind of conflict matters more than $0.09 per 1,000 questions, choose DeepSeek; it is in the example allow-list so an admin can switch to it from Settings. Mistral stays available too.

The shipped code default is still the local `qwen3.5:4b`, and it also did well at the new gate: 27 of 27 report cases and all 18 calibration cases on v3 (median 0.8 s, free), 24 of 25 on v2 (the same single conflict miss). It declined all three off-topic or near-miss calibration questions, including the poem question that the 0.75 gate lets through to the model. A machine with a GPU does not need a hosted model for this task; the hosted model is for machines without one.

Caveats. Forty-five cases is still small, and v3 was written by the same person who picked the models, so it is a spread test and not an independent benchmark. The checks are string checks. A tie at the top (three models at 27 of 27) means v3 is already close to saturated for strong models; the next step in difficulty would be longer, messier real documents.

Corrections after seeing results, so nobody has to guess. `region-us-carryover` first rejected any answer that mentioned "10" carry-over days; the v2 handbook summary says 10, so a careful answer that flags the disagreement was marked a leak. The case now requires "5" and no longer forbids "10". My first batch of v3 runs was thrown away: a second background loop was changing the workspace's model while other runs were in progress, so the files carried the wrong model names. Every run above was redone one at a time, and the runner now takes the model name from the answers and refuses to save a run if it changes partway.

The similarity gate was lowered from 0.80 to 0.75 after v3's calibration cases (see ADR 0012). With Qwen3 30B at 0.75: v3 passed 27 of 27 report and all calibration cases, v2 passed 24 of 25, the same single miss as at 0.80 (`conflict-carryover-deadline`: it quoted only one of two disagreeing documents).
