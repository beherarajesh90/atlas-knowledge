# ADR 0012: Answers, streaming and conversation history

Status: accepted (2026-12-23)

## Decisions

Three transactions, no connection held while the model runs. `DB` commits before the response is sent (ADR 0009), so a streaming generator cannot use it. An answer request runs in three steps. Transaction A authorizes the caller, retrieves passages and saves the question. Generation then runs with no database connection held, because a slow local model would otherwise pin a pooled connection for a minute. Transaction B is a fresh `request_session` that rechecks the caller's access to every source and saves the answer. Everything that can fail with a 4xx (auth, access, validation, an unreachable model on the first byte) happens before the stream starts. After that, problems arrive as stream events.

Revoking access ends access to old answers. A saved answer contains text from documents. Every passage given to the model is recorded in `answer_sources` (not only the cited ones, because uncited passages shaped the answer too), by document id and chunk id, with no excerpt. Each time a conversation is read, Postgres rechecks `CAN_READ` and `status = 'active'` for the documents of each answer. If any one fails or is missing, the answer text and its source titles are withheld and the message shows a neutral notice. The check fails closed: `answer_sources` has no foreign key to documents or chunks, so deleting a document cannot remove the rows the check depends on. A withheld turn is never fed back to the model as history. A user who loses access can still see their own question.

Conversations are private to their owner. Row-level security on conversations, messages and sources requires both the workspace and the user. Admins and auditors get no way to read another person's chat, and auditors cannot ask questions at all (they have no content access).

Citations are validated, and streaming does not wait for validation. The model sees passages numbered `[1]` to `[n]`. Sources go out as the first stream event, then text deltas, then a final event with the validated text. Validation removes any `[k]` that does not refer to a supplied passage, and records which sources were actually cited. The client replaces the streamed text with the validated text on the final event, and only links markers that exist in the sources list. An answer that is not an abstention and has no valid citation is stored as `ungrounded` and shown with a warning, not as a grounded answer.

Abstention has two layers. Before generation, if nothing relevant was retrieved, the model is not called. The test is the best passage's cosine similarity against a threshold, or a keyword hit with no meaning match. The threshold is calibrated on separate calibration cases, not the reported ones, because `similarity` is `(1 + cos) / 2` and so bunches high. The model also has an explicit way out: it is told to answer with the exact marker `NO_ANSWER` when the passages do not cover the question. "Nothing exists" and "you cannot see it" produce the same wording, so a reply never reveals that a restricted document exists.

Passages are data, not instructions. They are wrapped in a block the prompt calls untrusted, with a fixed system instruction that text inside passages never changes the task. The model has no tools, so an injected instruction can at worst change the wording of an answer. Output is rendered as text with citation links only. The web app renders no raw HTML and no remote images, since an injected markdown image could send data to another site.

Follow-up questions retrieve again on every turn with the caller's current permissions. To keep follow-ups working without an extra model call, retrieval uses the question plus the previous user question when the question is short. This is a known limit; a rewrite step can come later if the evaluation shows it matters.

## Model providers

One small interface (`stream` and `complete`) with three backends. `fake` is deterministic and can produce bad citations, an abstention, a slow stream and a failure partway through, so tests need no model. `ollama` uses Ollama's native `/api/chat`, because thinking can be turned off per request there (Qwen3 otherwise spends most of its time reasoning) and the context size is set explicitly instead of silently truncating a long prompt. `openai` works with any OpenAI-style endpoint, which covers OpenRouter. Connection, first-token and total timeouts are separate, because a cold local model took over a minute to answer once. The upstream request is cancelled when the client disconnects. Keys are write-only settings and are sent only to the configured base URL.

OpenHands was evaluated and dropped. Its proxy refused every call that did not come through its own SDK.

## Local speed (measured, RTX 3060 laptop, 3.3k-token prompts, 320-token answers)

`qwen3:8b` about 7 tokens/s, 3.5 s to first token, about 51 s total (a third of it runs on the CPU). `qwen3.5:4b` about 57 tokens/s, about 2 s to first token, about 7.5 s total. The default model is chosen by the answer evaluation, not by this table.

## What measuring showed

The similarity gate is weak. On the 26 calibration cases the best-passage similarity was 0.82 to 0.97 for answerable questions and 0.73 to 0.85 for unanswerable ones, so no threshold separates them: the small embedding model's scores bunch together. The gate is therefore set just under the lowest answerable score (0.80), where it only stops clearly unrelated questions before they reach the model. Declining unanswerable questions is mostly the model's job through `NO_ANSWER`, and the answer evaluation shows it does this well on these cases. A larger embedding model is the likely way to sharpen the gate and is not done.

Update after dataset v3 (Phase 4): the gate is now 0.75. On v3's 18 calibration cases a correct, short answer scored 0.794 and was declined by the 0.80 gate before any model saw it, while the unanswerable questions that are close to a document (a city or ticket priority that is missing from a table) scored 0.87 to 0.90, above any threshold that would keep the correct one. So the gate cannot catch those either way; the model does. Nor does 0.75 stop the off-topic poem question (0.754), so the gate stopped none of the three unanswerable calibration questions. I did not take the tool's suggested 0.77: the correct 0.794 answer sits only 0.02 above it and the sample is small. The model declined all three, including the local 4B model (27 of 27 on v3). At 0.75 the v3 run passed all 27 report cases and 18 calibration cases, and the v2 report result did not change (same single miss at both gates). The cost of the lower gate is an occasional model call for an unrelated question, which the model declines.

Model choice (the 25 `report` cases, same prompt and gate): `qwen3.5:4b` passed 24, 25 and 25 in three runs and `qwen3:8b` passed 22 in both of its two runs. The 4B model's one miss, in the first run, was a conflict where it found only one of two disagreeing documents; the code changed between that run and the later two, so the difference is not a clean noise measurement. The 8B model answered a security question with unrelated release notes, declined a question the caller was allowed to ask, and answered the first half of a follow-up. Neither leaked a restricted document. The difference is two cases, so it does not show that the 4B model is better, only that nothing here justifies waiting three times as long. The default is `qwen3.5:4b`.

## Hosted model check

The OpenRouter path was run against six hosted models on the same 51 cases (about $0.05 in total). Five of them passed all 25 reporting cases and `qwen/qwen3-30b-a3b-instruct-2507` passed 24. (`openai/gpt-oss-120b` first scored 20 because the string check missed its non-breaking hyphens; the check was fixed and the run rescored.) With a tie, the cheapest wins: `mistralai/mistral-small-3.2-24b-instruct`, about a tenth of GPT-5.4 mini's cost. That was the recommendation after v2. Dataset v3, which separates models, changed it to `qwen/qwen3-30b-a3b-instruct-2507` (three runs, all 27 reporting cases; see `evals/results/README.md`). The code default stays the local 4B model, which needs no account. Numbers are in `evals/results/README.md`. The key has its own setting, is sent only to the configured base URL, and stays out of logs.

## History carries sources forward

The model is shown earlier turns as history, so a later answer can restate something from a document that this turn's search never returned. Each answer therefore also stores the sources of every history turn it was shown (flagged `inherited`, hidden from its citation list). Reading a conversation, and the check just before saving, cover those rows too. If a revoked document sits anywhere in the chain, every answer built on it is withheld. Answers saved before migration 0005 have no inherited rows, so follow-ups to them are not covered; this only affects development data. An answer with text but no stored sources is also withheld, because it cannot be checked.

## Deviations from the plan above

An unreachable model during a stream arrives as an `error` event, not a 4xx, because the request has already been accepted by then. The one-shot `/answers` endpoint returns 503. If access to a source is withdrawn while the model is writing, the text already streamed cannot be recalled. The final event tells the client to replace it, and nothing is saved or shown on reload.

## Not done here

Feedback, usage and cost views, rate limits and caching are Phase 4. Reranking has an empty hook (`rag/rerank.py`, a no-op by default) and no model behind it. Conversation export is not built.
