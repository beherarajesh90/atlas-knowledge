# 0013: Usage, limits, feedback, settings and stored evaluation runs

Status: accepted (Phase 4)

## Context

Phase 3 answers questions. A workspace now needs to see what that costs, stop one person or one bug from running up the bill, hear whether answers are any good, and compare one model or prompt against another before switching. None of this may weaken the privacy rules from ADR 0012: chats belong to their owner, and admins and auditors cannot read them.

## Decisions

Usage has its own table. `usage_events` holds who asked, when, which model, token counts, the cost and how it ended, and no text. It is not a view over `messages`, because messages are private to their owner and vanish when a conversation is deleted, while a bill and a rate limit must not. The app role cannot delete usage rows. One row is reserved when an answer starts and finished when the answer is saved, cancelled or failed, so every attempt has a record. If a provider reports no token counts (a dropped connection), tokens are estimated from text length and the row says so. Cost is the provider's own figure when it gives one (OpenRouter does), else tokens times a configured price, else unknown; a local model costs 0 and a question declined without calling a model costs 0.

Limits are enforced in Postgres, not Redis. Postgres is needed for every request anyway, so no second system's outage changes what is enforced. The check runs first in the transaction that starts an answer, under a transaction-level advisory lock per user, so two simultaneous questions cannot both pass the hourly limit (tested with six at once). A refusal rolls the transaction back, so it leaves no conversation or message, and it returns 429 with `Retry-After` before any streaming starts. The workspace-wide daily budget is not locked, to avoid serialising everyone, so a burst can pass it by a few; the settings screen says so. The defaults are 60 questions per person per hour and 2,000 per workspace per day.

Settings hold the limits and a model name. The provider address and the API key stay in the server's environment. A workspace admin can only pick a model from an allow-list the operator sets (`ATLAS_LLM_ALLOWED_MODELS`), and the request still goes to the configured address with the configured key. That keeps one workspace from pointing the API at another host (server-side request forgery) or exfiltrating the key. Editing a key in the browser is a larger design (encryption at rest, rotation, per-workspace routing) and is not built; the screen shows only whether a key is configured. Changes are audited with before and after values.

Feedback is a rating on one's own answer, with a fixed list of reasons and an optional 500-character note. The row copies the model and prompt version so an admin can see how a model is rated without ever touching the question or answer. Admins and knowledge managers can read ratings; employees and auditors cannot, because the notes are free text. Only the author can change or remove a rating, enforced by row-level security as well as the endpoint, and an answer that is withheld (access revoked) cannot be rated.

Evaluation runs are stored in the workspace. The runner uploads a finished run (with the dataset fingerprint, model, prompt version, similarity gate and the code version at run time) through an endpoint open to admins and knowledge managers (the runner signs in as a knowledge manager). The Quality screen lists runs and compares any two: what differs in the setup, the measures with better, worse or same (timings and token counts within 10 to 15 percent count as the same), and the cases that got worse, got better or failed in both, with both answers side by side. It warns when the two runs used different data and when the sample is small. Runs are triggered from the command line, not the browser, because the runner signs in as several demo users.

## Not built, and why

Caching answers: answers take about a second, and a cache shared across people risks showing one person what another may read. Nothing measured justifies it. Langfuse: it adds several services of its own to run; the traces and usage views here cover the same questions for now. A larger embedding model to sharpen the similarity gate: wait for a harder evaluation set to show retrieval misses first. Running evaluations from the browser, per-workspace provider keys and export of usage are future work.

## Consequences

Every question now costs one extra short transaction step and one row. The usage table grows with traffic, so rows older than `ATLAS_USAGE_RETENTION_DAYS` (default 400, 0 keeps them) are deleted. The maintenance service does this hourly through one database function that takes only a cutoff time (migration 0008); the app role still cannot delete usage rows, so nobody can erase their own usage to get around a limit. Limits count attempts, including ones that fail or are stopped, which is deliberate: they cost the same.
