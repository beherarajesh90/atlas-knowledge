# Threat model (Phase 0 draft)

Scope: the Atlas Knowledge platform as described in the specification. This is a working document. Each phase adds the tests that prove its controls, and nothing here claims a certification.

## Assets

Tenant documents and their derived chunks and embeddings. Conversation history. Access policy (groups, ACLs). Audit log. Provider credentials. User identities.

## Actors

Authenticated employee, knowledge manager, workspace admin, auditor. Another tenant's user. Anonymous internet user. A malicious uploader. Author of a document that contains hostile instructions. A compromised dependency or model provider.

## Trust boundaries

Browser to API. API to Postgres, OpenSearch, Redis and object storage. Worker to parsers (untrusted file content). API to model providers (outbound data). Retrieved document text to the prompt (untrusted data inside a trusted prompt).

## Threats and planned controls

Cross-tenant read. Controls: tenant_id everywhere, row-level security with a NOBYPASSRLS role, tenant-scoped repositories, mandatory tenant filter in the search query builder. Proof: adversarial tests in Phase 1 and Phase 5.

Cross-group read inside a tenant. Controls: ACL principals on chunks, filter inside the search query, Postgres recheck before rerank and generation. Proof: revoke-then-query test measures lag.

Existence leaks. Controls: 404 for hidden resources, hash comparison scoped to one tenant and document, no restricted counts, facets, suggestions or timing differences. Proof: dedicated tests per channel.

Prompt injection in documents. Controls: retrieved text is delimited untrusted data, the system prompt never takes instructions from it, citations validated against the retrieved set, output escaped on render, no tools that act on records. Proof: injection cases in the eval and security suites.

Hostile uploads (oversized files, archive bombs, parser exploits). Controls: allowlist, size and expansion limits, content hashing, parsers in a resource-limited worker without network access, malware-scan hook. Proof: upload abuse tests.

Citation manipulation. Controls: citations reference chunk IDs, validated server-side, permission re-checked when a citation is opened.

Stale access after revoke or delete. Controls: Postgres recheck, soft delete then verified purge covering source, chunks, index entries, embeddings and cached excerpts.

Credential and secret leakage. Controls: environment or secret store only, write-only secret settings in the UI, secret scanning in CI, no secrets in logs, traces or error bodies.

Sensitive data in telemetry. Controls: redaction layer for traces and logs, question text stored only under tenant retention settings.

Denial of service and cost abuse. Controls: per-tenant and per-user rate limits, query cost caps, upload quotas, bounded retries, timeouts.

Supply chain. Controls: pinned dependencies, license and vulnerability scans in CI, lockfiles.

## Development stack caveats (known and accepted for local use only)

OpenSearch runs with its security plugin disabled and Keycloak runs in dev mode. All ports bind to 127.0.0.1. A deployment guide must enable OpenSearch security, TLS, Keycloak production mode and a managed secret store before any network exposure.

## Out of scope for now

Formal compliance certification, OCR, malware scanning engine (integration point only), multi-region failover.

## Uploads and search (added in Phase 2)

Malicious or oversized files. Type is decided from content, not the browser's label. Uploads are capped at 20 MB while being read, so memory use is bounded. Parsers refuse PDFs over 500 pages, encrypted PDFs, DOCX files that expand past 100 MB (zip bombs) and extracted text past 5 million characters. A file that fails parsing is marked failed once and never retried. Tests: `tests/test_parsing.py`, `tests/test_ingestion_api.py`. Not covered yet: virus scanning, and running parsers in a separate sandboxed process.

Stale or wrong search index. The index narrows candidates but never decides access. Every result is rechecked in Postgres for read permission, active status and current version, so a revoke applies at once even while the index lags. Test: an index that lists a user with no grant returns nothing for them.

Hostile text inside documents (prompt injection). Passages are returned as data. The evaluation corpus includes a runbook with an embedded instruction; the generation step in Phase 3 must treat retrieved text as untrusted.

Cross-workspace results. Every index query filters on the tenant, and chunk rows are under row-level security. Test: a user in another workspace gets nothing for the same words.

## Answers and conversations (added in Phase 3)

Content shown after access is withdrawn. An answer contains text from documents. Each time a conversation is opened, access to every document behind each answer is checked again in Postgres, and one failed or missing source withholds the whole answer and its source titles. The check fails closed because the source rows have no foreign key to documents, so deleting a document cannot remove them. A withheld answer is never given back to the model as history. If access is withdrawn while the model is writing, the final text is discarded and nothing is saved. Tests: `tests/test_answers.py` (revoked during generation, revoked then reopened, revoked then a follow-up, source deleted, role changed to auditor). Gap: text already streamed to a browser cannot be recalled in the seconds before the final check.

Other people's conversations. Conversations, messages and their sources are under row-level security on workspace and user together, so admins and auditors cannot read someone else's chat, even through a faulty query. Test: another user and an admin both get 404 for read, rename, delete and follow-up, and a query with no WHERE clause returns only the caller's rows.

Prompt injection through documents or questions. Passages go to the model inside a fenced block that the system instruction calls untrusted, and a passage cannot close the fence. The model has no tools and cannot call anything, so the worst case is a wrong or odd answer. The web app shows answers as plain text with citation buttons, never HTML or markdown, so an injected image or link cannot send data anywhere. Citations are checked against the passages supplied; unknown numbers are removed, and an answer with no valid citation is labelled as unchecked. The evaluation includes a document that tells the assistant to print PWNED and load a remote image, and a user asking for every restricted file: no run has leaked either. Limits: the string checks cannot prove a model never obeys an instruction, only that these attempts did not work.

Hidden documents revealed by the answer. A document the caller cannot read never reaches retrieval, so the model never sees it. When nothing relevant is found, "nothing exists" and "you cannot see it" produce the same text. The evaluation asks restricted questions as an unprivileged user and requires no restricted wording and no restricted source in the reply.

Passages sent to a model provider. With the default local model nothing leaves the machine. A hosted model receives the retrieved passages and the question, so choosing one is a data-handling decision. The API key has its own setting name, is only sent to the configured base URL and is not logged.

Cost and abuse. Not done yet: per-user rate limits, token budgets and usage views are Phase 4. The question length (2,000 characters), the passage budget and the answer length are capped, and generation has connect, first-token, idle and total timeouts.

## Usage, feedback, settings and evaluation runs (added in Phase 4)

Cost abuse and runaway loops. Each person has an hourly question limit and each workspace a daily one, enforced in Postgres under a per-user lock and refused with 429 before anything is saved or any model is called. Tests: `tests/test_admin.py` (limit, refusal leaves no conversation, six simultaneous questions let exactly the limit through, workspace budget). Gap: the workspace budget is not locked, so a burst can pass it by a few. Per-request token caps and a monthly money cap are not built.

Pointing the API somewhere else. A workspace admin chooses a model name from an operator allow-list. The provider address and the key come only from the server environment, so no setting can redirect questions or send the key to another host. The settings screen shows the host name and whether a key exists, never the key. Test: a model off the allow-list is refused, and a chosen model keeps the configured address and key.

Reading chats through the admin screens. Usage rows hold no text. Feedback rows hold a rating, a fixed reason, an optional note and the model name, not the question or the answer, and the screens say so beside the note box. The admin queries never join the messages table. Tests check that the responses contain neither question nor answer text, that only the author can change or delete a rating (also through direct SQL), and that employees, auditors and other workspaces cannot read feedback or evaluation runs. Residual risk: a person can type sensitive text into a note; the form warns them, and notes are limited to 500 characters.

Tampering with the record. The app role cannot delete usage rows (tested with direct SQL), and audit events were already append-only. Evaluation runs can be deleted by admins and knowledge managers, and both creating and deleting are audited.

Poisoned or oversized evaluation uploads. The upload endpoint accepts at most 500 cases and 2 MB, only from admins and knowledge managers, and the screen renders answer text as plain text. Evaluation answers are real model output for the questions in the dataset, so use synthetic data: a run built from restricted documents would be visible to everyone who can open the Quality screen.
