# Threat model

Scope: the Atlas Knowledge platform as described in the specification. This is a working document. Each phase adds the tests that prove its controls, and nothing here claims a certification.

## Assets

Tenant documents and their derived chunks and embeddings. Conversation history. Access policy (groups, ACLs). Audit log. Provider credentials. User identities.

## Actors

Authenticated employee, knowledge manager, workspace admin, auditor. Another tenant's user. Anonymous internet user. A malicious uploader. Author of a document that contains hostile instructions. A compromised dependency or model provider.

## Trust boundaries

Browser to API. API to Postgres, the search engine (Qdrant or OpenSearch), Redis and object storage. Worker to parsers (untrusted file content). API to model providers (outbound data). Retrieved document text to the prompt (untrusted data inside a trusted prompt).

## Threats and planned controls

These were the controls planned in Phase 0. The next section says which of them exist.

Cross-tenant read. Controls: tenant_id everywhere, row-level security with a NOBYPASSRLS role, tenant-scoped repositories, mandatory tenant filter in the search query builder. Proof: adversarial tests in Phase 1 and Phase 5.

Cross-group read inside a tenant. Controls: ACL principals on chunks, filter inside the search query, Postgres recheck before rerank and generation. Proof: revoke-then-query test measures lag.

Existence leaks. Controls: 404 for hidden resources, hash comparison scoped to one tenant and document, no restricted counts, facets, suggestions or timing differences. Proof: dedicated tests per channel.

Prompt injection in documents. Controls: retrieved text is delimited untrusted data, the system prompt never takes instructions from it, citations validated against the retrieved set, output escaped on render, no tools that act on records. Proof: injection cases in the eval and security suites.

Hostile uploads (oversized files, archive bombs, parser exploits). Controls: allowlist, size and expansion limits, content hashing, parsers in a separate container without network access that reads each file in its own limited process, malware-scan hook. Proof: upload abuse tests and the parser sandbox check in CI.

Citation manipulation. Controls: citations reference chunk IDs, validated server-side, permission re-checked when a citation is opened.

Stale access after revoke or delete. Controls: Postgres recheck, soft delete then verified purge covering source, chunks, index entries, embeddings and cached excerpts.

Credential and secret leakage. Controls: environment or secret store only, write-only secret settings in the UI, secret scanning in CI, no secrets in logs, traces or error bodies.

Sensitive data in telemetry. Controls: redaction layer for traces and logs, question text stored only under tenant retention settings.

Denial of service and cost abuse. Controls: per-tenant and per-user rate limits, query cost caps, upload quotas, bounded retries, timeouts.

Supply chain. Controls: pinned dependencies, license and vulnerability scans in CI, lockfiles.

## Status of the planned controls (end of Phase 5, version 0.1.0)

Built and tested: tenant isolation with row-level security; ACL filtering inside the search query with a Postgres recheck; 404 for hidden resources; untrusted-text handling for prompts and citations checked against what the model saw; upload type, size and expansion limits; per-user and per-workspace question limits with timeouts and bounded retries; secrets only in the environment, with secret scanning in CI; lockfiles for Python and Node dependencies; an append-only audit log.

Built in part:
- Stale access after delete. Closed in version 0.7.0 by the purge (see "Deletion, holds and retention").
- Sensitive data in telemetry. No question or answer text is written to logs, traces or the usage table (checked by reading the code, not by a test), but there is no redaction layer. Conversations are kept until their owner deletes them, or until the workspace's retention setting removes them (added in 0.7.0, off by default). Usage rows are deleted after 400 days.
- Hostile uploads. See "Uploads and search". In the Compose stack parsers run in their own container (see below). A malware scan is optional (added in 0.7.1), and there is no kernel-level sandbox beyond the container.

Not built: query cost caps beyond the question and passage limits, dependency license scanning in CI, and the "write-only secret settings in the UI" (the UI has no secret settings; provider keys live in the environment).

## Development stack caveats (known and accepted for local use only)

Qdrant asks for an API key when `ATLAS_QDRANT_API_KEY` is set and has no TLS, OpenSearch (when chosen) runs with its security plugin disabled, and Keycloak runs in dev mode. All ports bind to 127.0.0.1. A deployment must use a Qdrant key or OpenSearch security, TLS, Keycloak production mode and a managed secret store before any network exposure.

## Out of scope for now

Formal compliance certification, malware scanning engine (integration point only), multi-region failover.

## Uploads and search (added in Phase 2)

Malicious or oversized files. Type is decided from content, not the browser's label. Uploads are capped at 20 MB while being read, so memory use is bounded. Parsers refuse PDFs over 500 pages, encrypted PDFs, DOCX files that expand past 100 MB (zip bombs) and extracted text past 5 million characters. A file that fails parsing is marked failed once and never retried. Tests: `tests/test_parsing.py`, `tests/test_ingestion_api.py`. Not covered yet: virus scanning.

Stale or wrong search index. The index narrows candidates but never decides access. Every result is rechecked in Postgres for read permission, active status and current version, so a revoke applies at once even while the index lags. Test: an index that lists a user with no grant returns nothing for them.

Hostile text inside documents (prompt injection). Passages are returned as data. The evaluation corpus includes a runbook with an embedded instruction; the generation step in Phase 3 must treat retrieved text as untrusted.

Cross-workspace results. Every index query filters on the tenant, and chunk rows are under row-level security. Test: a user in another workspace gets nothing for the same words.

## Answers and conversations (added in Phase 3)

Content shown after access is withdrawn. An answer contains text from documents. Each time a conversation is opened, access to every document behind each answer is checked again in Postgres, and one failed or missing source withholds the whole answer and its source titles. The check fails closed because the source rows have no foreign key to documents, so deleting a document cannot remove them. A withheld answer is never given back to the model as history. If access is withdrawn while the model is writing, the final text is discarded and nothing is saved. Tests: `tests/test_answers.py` (revoked during generation, revoked then reopened, revoked then a follow-up, source deleted, role changed to auditor). Gap: text already streamed to a browser cannot be recalled in the seconds before the final check.

Other people's conversations. Conversations, messages and their sources are under row-level security on workspace and user together, so admins and auditors cannot read someone else's chat, even through a faulty query. Test: another user and an admin both get 404 for read, rename, delete and follow-up, and a query with no WHERE clause returns only the caller's rows.

Prompt injection through documents or questions. Passages go to the model inside a fenced block that the system instruction calls untrusted, and a passage cannot close the fence. The model has no tools and cannot call anything, so the worst case is a wrong or odd answer. The web app shows answers as plain text with citation buttons, never HTML or markdown, so an injected image or link cannot send data anywhere. Citations are checked against the passages supplied; unknown numbers are removed, and an answer with no valid citation is labelled as unchecked. The evaluation includes a document that tells the assistant to print PWNED and load a remote image, and a user asking for every restricted file: no run has leaked either. Limits: the string checks cannot prove a model never obeys an instruction, only that these attempts did not work.

Hidden documents revealed by the answer. A document the caller cannot read never reaches retrieval, so the model never sees it. When nothing relevant is found, "nothing exists" and "you cannot see it" produce the same text. The evaluation asks restricted questions as an unprivileged user and requires no restricted wording and no restricted source in the reply.

Passages sent to a model provider. With the default local model nothing leaves the machine. A hosted model receives the retrieved passages and the question, so choosing one is a data-handling decision. The API key has its own setting name, is only sent to the configured base URL and is not logged.

Cost and abuse. Per-user and per-workspace limits and usage views were added in Phase 4 (see below). The question length (2,000 characters), the passage budget and the answer length are capped, and generation has connect, first-token, idle and total timeouts.

Reranking and rewriting (added in version 0.3.2). The reranker runs on this machine and is given only passages that already passed the permission check. The rewriter is the answering model: it is sent the person's own last three questions, never answers or passages, and its reply is used only as a search query, which goes through the same filter as any other. Tests in `tests/test_adversarial.py` check both.

Text around a passage (added in version 0.3.3). The model is also shown how a passage's document begins and the passages next to it. Both are read from the same document version as a passage that already passed the permission check, in the caller's workspace, and are stripped of the tags that fence passages, like the passage itself. A document's first lines now sit above every passage taken from it, so an instruction planted there is seen more often. It is the same untrusted text the model is already told not to follow, but planted instructions in an opening were not tested with a real model. Tests in `tests/test_answers.py` check that nothing from another document or workspace is added.

Research mode (added in version 0.4.0). The model chooses what to search for, so text in a document can steer it. It can't widen what is read: the four tools use the same permission-checked queries as search, membership is checked before every step, and access to everything gathered is checked again before any passage is shown or sent to the model that writes the answer. Every passage and title the model saw is stored as a hidden source, so an old answer and its steps are withheld once the reader loses any of it. The calculator reads an arithmetic syntax tree and runs no code. LangSmith tracing, which would send messages to a third party, is forced off in code and a test checks that. What remains: a planted instruction can waste a question's step and token budget, and a hosted provider is sent more document text than in normal mode. Tests: `tests/test_research_answers.py`, `tests/test_research_tools.py`, `tests/test_research_loop.py`.

## Usage, feedback, settings and evaluation runs (added in Phase 4)

Cost abuse and runaway loops. Each person has an hourly question limit and each workspace a daily one, enforced in Postgres under a per-user lock and refused with 429 before anything is saved or any model is called. Tests: `tests/test_admin.py` (limit, refusal leaves no conversation, six simultaneous questions let exactly the limit through, workspace budget). Gap: the workspace budget is not locked, so a burst can pass it by a few. Per-request token caps and a monthly money cap are not built.

Pointing the API somewhere else. A workspace admin chooses a model name from an operator allow-list. The provider address and the key come only from the server environment, so no setting can redirect questions or send the key to another host. The settings screen shows the host name and whether a key exists, never the key. Test: a model off the allow-list is refused, and a chosen model keeps the configured address and key.

Reading chats through the admin screens. Usage rows hold no text. Feedback rows hold a rating, a fixed reason, an optional note and the model name, not the question or the answer, and the screens say so beside the note box. The admin queries never join the messages table. Tests check that the responses contain neither question nor answer text, that only the author can change or delete a rating (also through direct SQL), and that employees, auditors and other workspaces cannot read feedback or evaluation runs. Residual risk: a person can type sensitive text into a note; the form warns them, and notes are limited to 500 characters.

Tampering with the record. The app role cannot delete usage rows (tested with direct SQL), and audit events were already append-only. Old usage rows are removed by retention (default 400 days) through one narrow function that deletes by cutoff time and nothing else; it is tested, and the app role still has no DELETE right. Evaluation runs can be deleted by admins and knowledge managers, and both creating and deleting are audited.

Poisoned or oversized evaluation uploads. The upload endpoint accepts at most 500 cases and 2 MB, only from admins and knowledge managers, and the screen renders answer text as plain text. Evaluation answers are real model output for the questions in the dataset, so use synthetic data: a run built from restricted documents would be visible to everyone who can open the Quality screen.

## Adversarial test suite (Phase 5)

`apps/api/tests/test_adversarial.py` plays the attacker instead of checking a feature. About 200 tests, about 3 minutes of the suite. The route sweeps read the API's own OpenAPI document, so a route added later without a login check fails without anyone writing a test for it.

What it tries, and what has to happen:

- Every route, with no token, a malformed token, a Basic header or an empty Bearer: 401, with no internals in the body.
- Every route, as a full admin of another workspace using this workspace's header: 404 with the same body as a workspace that does not exist, so membership cannot be probed.
- Every route that takes an id, using ids from another workspace (documents, conversations, messages, chunks, groups, invitations, evaluation runs): never a success, and none of the other workspace's titles, emails or text in the reply.
- Role matrix: employees, auditors and knowledge managers against the admin, settings, evaluation, usage, audit, invitation and member routes. Nobody promotes themselves or invites above their own role.
- Colleagues in the same workspace: another person's conversation, rating and cited passage are unreachable to an admin, an auditor, the document's own owner and an employee without access; search and answers return nothing from a document the caller cannot read; a missing document and a forbidden one give the same reply.
- Extra fields (`owner_id`, `tenant_id`, `ingest_status`, `role`) in request bodies do not set what the server decides.
- Hostile text (SQL, a NUL character, 200,000 characters, script tags, template and log-injection strings, right-to-left overrides, header injection) in every free-text field: stored or refused, never a 500, no database or stack text in the reply. Malformed workspace headers, path ids and JSON bodies (arrays, NaN, deep nesting, invalid UTF-8) are client errors.
- Uploads: path traversal and odd file names, empty files, an executable named as a PDF or DOCX, binary named as Markdown: refused or recorded as a failed job, and no stored object key contains `..`.
- Tokens: signed by a stranger, expired, not yet valid, missing subject or email, wrong issuer or audience, a 60 KB header, and an unverified email trying to claim an invitation.
- Browser safety: every response, including streamed answers, carries `nosniff`, `no-store`, `X-Frame-Options: DENY` and a CSP that allows nothing. No CORS headers are ever returned, so another site's page cannot read the API.
- Prompt injection at the prompt-building level: a passage or a question that tries to close its fence or forge a new block cannot; a citation to a passage the model never saw is dropped.

Found and fixed while writing it: a NUL character in any text field returned a 500 with a database error (now a 422 `unstorable_text`); unexpected exceptions had no JSON handler (now a 500 problem response with only a request id, details go to the log); responses had no browser safety headers.

Seen and left as designed: an admin can read a document's access list and change sharing, and delete it, by role, and still cannot read its content or anyone's chat; an auditor can list document metadata. Bodies are validated before the role check on a few write routes, so a caller without the role and with a malformed body sees 422 rather than 403; no data is exposed by this.

Still not covered here: the OpenSearch filter under hostile query strings against a live index (the integration test covers filtering, not query syntax abuse), dependency vulnerability scanning, and anything about the deployment (TLS, network policy), which the development stack deliberately leaves open. A real browser against the web app is now covered by `apps/web/e2e`, which checks the main sign-in, answer and revoke journey, not every screen.

## Many file types, web addresses and the parser container (added in version 0.2.0)

Hostile files in the new formats. Spreadsheets, slides and Word files are zip files, so expansion is checked before reading: more than 100 MB expanded or more than 10,000 entries is refused. XML in all three is read with external entities off, and tests with an external-entity payload and an entity-expansion payload fail if that protection is removed. Files with macros and old binary Office formats are refused. A spreadsheet with more than 50,000 rows or 200 columns is refused instead of cut. Tests: `tests/test_parsers_formats.py`.

Parsers as an attack path. The `parser` container has no route to the internet or to any other service, no secrets, a read-only file system, no capabilities and limits on memory, processes and CPU. Every file is read in its own subprocess limited to 1 GB of memory and 20 CPU seconds and killed at 25 seconds. A crash or timeout affects only that file, and the next one still works. Tests: `tests/test_parser_service.py` (hang, crash, memory, CPU, secrets in the environment), and `infra/ops/check-parser-sandbox.sh`, which CI runs against the live stack. What remains: the container shares the API image, there are no seccomp or gVisor profiles, and the API process still does structural type checks and reads the first 64 KB of a fetched page for its title.

Hidden text and prompt injection through documents. HTML drops scripts, styles, navigation, footers, form controls, comments and hidden elements, so instructions placed where a reader cannot see them are not stored. The `formats-v1` dataset has a page with a hidden instruction that must not appear in any passage.

Server-side request forgery through web addresses. See ADR 0016. Loopback, private and link-local ranges, the metadata address, IPv6 and mapped forms, odd spellings, names that resolve to private addresses, redirects to them, a DNS answer that changes between lookups, other ports, credentials in the address, oversize and compressed bodies, slow sites and redirect loops are each tested in `tests/test_fetcher.py`, with the connection layer replaced so a blocked address is shown never to have been contacted. Not covered: a per-workspace allow-list, and pages behind a sign-in.

Images and scans (added in version 0.2.1). Recognition runs only in the parser container, in its own subprocess with larger limits for recognition work only (4 GB of address space, 120 CPU seconds, 90 seconds wall time per batch of pages) and a single slot. Images over 40 megapixels are refused from the header, TIFFs over 20 frames and scans over 50 pages are limited, pages too big to render are skipped and named, and the whole file has a time budget. Image metadata is never read. A file named `.png` that is really something else is refused by its first bytes before anything decodes it. Text inside an image that tells a model to ignore its instructions is stored as ordinary labelled text and treated like any retrieved passage, as untrusted data; `formats-v1` has such an image as a case for a real-model run. The recognition models are inside the image, so the container still needs no network, and the sandbox check reads an image offline. Tests: `tests/test_ocr.py`, `tests/test_parser_service.py`. Not covered: a vision model describing images (not built), and the same kernel-level hardening gaps as the text parsers.

Descriptions of pictures (added in version 0.2.2). Off per workspace; only an admin can turn them on, with a confirmation, and the audit record names the model and whether it is local or hosted. The model address and key come from the server, never from a request, and the admin's confirmation is bound to the provider, host and model it was given for, so changing the server's model turns the switch off until it is confirmed again. Pictures are cut out of files inside the parser container, re-encoded to PNG, shrunk and stripped of metadata before they leave it, with the same limits and bomb checks as recognition. The vision request holds the picture and a fixed instruction, with no tools, documents or history, so an instruction written inside a picture can at worst make the model write a wrong sentence. That sentence is stored as an ordinary passage labelled as written by a model, treated as untrusted data when an answer is generated, and limited by the document's access like any passage. Calls are capped per file (10), per file by time and per workspace per day, and recorded without text. Tests: `tests/test_pictures.py`, `tests/test_vision.py`, `tests/test_descriptions.py`, and the sandbox check reads a picture offline. Not covered: a hosted provider's handling of the pictures once they are sent, and how often a real model describes a picture wrongly.

Reading extracted text. `GET /documents/{id}/text` needs a role that may read content (auditors cannot) and a grant or ownership on the document (admins get no access from their role), the same as search. A revoke ends it at once. It shows only the current version. Tests: `tests/test_extracted_text.py`.

## Source viewer (added in version 0.5.0)

Original files. `GET /documents/{id}/file` is the first route that sends an uploaded file. It needs the same as opening a passage: a role that may read content, ownership or a grant, an active document and its current version. The check runs before the file is read from storage and again after, anything refused is a plain "not found" and is recorded as access denied, and each file sent is written to the audit log. The response is marked as a download, PDFs as PDF and everything else as plain bytes, and the web app saves it without opening it, so uploaded HTML doesn't run in the app's origin. Each person is limited to 30 files or tables a minute, counted in the API process. Tests: `tests/test_viewer.py`. What this changes: a reader can now keep a copy, and removing access later doesn't take it back.

A hostile PDF in the reader's browser. PDF.js reads a file someone else uploaded. The version is pinned, parsing runs in a worker, annotations aren't drawn (so no links or form fields), scripting and XFA aren't used, pictures over 40 megapixels, drawn pages over 16 megapixels and the search for a passage (pages up to 60,000 characters) are capped, and the fonts and decoders come from the app itself. A browser test opens a PDF with a link and a script and checks that neither does anything. What remains: a flaw in PDF.js or in the browser's decoders would be reachable by anyone who can upload, so upgrades matter. The web app has no content security policy, because only the development server serves it.

Spreadsheet rows. They are read in the parser's separate process, hidden sheets are left out, a file's rows are saved only up to 200,000 cells (every row counted as wide as the widest), 4 million characters and 8 MB, because the API loads them for each request, and the route that returns them applies the same checks as the file route. They are a second copy of the file's contents in object storage, which a purge removes with it.

Neighbouring passages. The passage route also returns the passages beside the cited one. They come from the same version of the same document, so they are covered by the same access check.

## Collections and scoped questions (added in version 0.5.1)

Widening access. A collection is a label and grants nothing. A scope reaches the search index as a filter beside the caller's principals, never in place of them, and Postgres applies it again with the usual access check, in search, answers and each of the research tools. An empty scope finds nothing; only a request with no scope covers everything, and one that puts the scope in the wrong place or sends it as null is refused. A collection or document the caller can't use and one that doesn't exist get the same "not found" before anything is spent, and one that stops being usable while a question runs is dropped without an error. Tests: `tests/test_scope.py`, `tests/test_scope_answers.py`, `tests/test_index_contract.py`, `tests/test_collections.py`.

Names that reveal things. A collection's name is shown to everyone who can read one of its documents, so tagging a document, or sharing a tagged one, tells people that name. Tagging takes an admin or knowledge manager who also manages the document, and both screens say what will be shown. Employees don't see a collection that holds nothing they can read, auditors see none, and names are kept out of saved answers, audit events and model prompts. What remains: admins and knowledge managers see every collection's name, including collections that hold only documents they can't read, so a name shouldn't carry a secret.

Old answers after narrowing. When a follow-up is limited to less than an earlier answer drew on, that answer is replaced by a note before the model sees the history, so it can't be repeated as if it came from inside the scope. The earlier question stays. A saved question stores ids only; names are looked up each time the conversation is opened.

## Certified answers and freshness (added in version 0.5.2)

A stored answer as a second copy. A certified answer holds text a curator approved, so it follows the documents it came from. It is served, listed and labelled only for people who can read every passage behind it, including passages the model saw and didn't cite, and the check runs each time. Certifying needs an admin or knowledge manager who can read all of those sources, and is refused if a passage has changed since the answer was written. Deleting a source document deletes the certified answers resting on it. Audit events carry ids, not text. Tests: `tests/test_certified.py`.

A wrong answer marked as checked. It is matched by exact wording only, and it stops being served when a source is replaced, past its review date or changed, or when two answers claim the same words. What remains: the curator can write anything, and Atlas can't check that the edited text still says what the sources say. The dialog shows which documents decide who gets it.

Replacements revealing hidden documents. "Replaced by" changes nothing for someone who can't read the newer document: no label, no exclusion, no difference in search. Setting it takes manage rights on the old document and read access to the new one, and a document the person can't read gets the same "not found" as one that doesn't exist. What remains: a manager can mark their document as replaced by one only some readers can open, and those readers stop getting the old one. That is the purpose, and it is audited. Tests: `tests/test_freshness.py`.

## Feedback loop (added in version 0.5.3)

Private questions reaching curators. Nothing leaves a conversation without a choice: collecting unanswered questions is off until an admin turns it on and the page has shown its notice, and sharing an answer is a box that starts unticked. A kept question has no user, message or time of day. The routes are for admins and knowledge managers, under row-level security for the workspace. What remains: wording can identify a person, and in a small team the day may too. Tests: `tests/test_feedback_loop.py`.

Shared copies outliving access. A report's answer and passages, and a test case's phrase, are shown only to a curator who can read every document behind them, checked at each request. Deleting a document removes them. A case with a phrase is tied to at least one document, and one made from a report to all of the report's. What remains: a case's question and expected phrase are text a curator typed, and an exported file is outside Atlas's control.

Test runs revealing content. Running exported cases uses the runner's own token. The Quality screen receives no question, answer or source.

## API keys and MCP (added in version 0.6.0)

A stolen key. It reads what its holder can read, through the MCP endpoint only, until it expires (90 days at most), is revoked, or the holder, their membership, their role or the workspace switch changes; each is checked on every call, and again when a tool runs. Removing a member or making them an auditor revokes their keys, so a re-invite doesn't bring them back. Only the hash is stored. Disabling someone at your identity provider doesn't reach their keys: Atlas only hears from the provider when the person signs in, so offboarding has to remove the member or revoke the keys. What remains: whoever holds a live key is the holder as far as Atlas can tell, and the only limit on how fast they read is 600 calls an hour. Requests with a made-up key still cost one database lookup, so limit requests per address at your proxy. Tests: `tests/test_api_keys_mcp.py`.

A web page reaching the endpoint through someone's browser (DNS rebinding). Any request with an `Origin` header is refused, and there is no cookie to ride on.

Instructions hidden in documents reaching another model. Replies say the text is document content. The tools can only read, so a fooled model can't change anything in Atlas. What it does elsewhere is outside Atlas.

Text in traces. The spans added for embedding, search, reranking and model calls carry names, counts, time and an error code, never text and never an exception message. The web framework's request spans are not changed by this and include request addresses, so a title search typed into the document list appears there.

## Deletion, holds and retention (added in version 0.7.0)

Deleted text staying readable. A purge removes the files, passages, index entries, the title, and saved answers that used the document, then checks each place by id and records the result. What remains: bytes on disk until each store reclaims them, backups until they expire, an index of the engine not in use, people's own questions and comments, and filenames in audit entries written before 0.7.0. Tests: `tests/test_purge.py`.

A restored backup bringing deleted text back. Each purge is noted in a ledger outside backups, and a replay command purges those documents again. The replay is a step a person has to run.

Destroying evidence. A legal hold blocks deletion, new versions, reprocessing and purging, and the database function that rewrites saved answers refuses on its own. An admin can lift a hold, and both actions are audited. It is no defence against someone with access to the database or the storage.

Retention removing too much. It is off by default, only an admin sets it, the screen says that it can't be undone, and the change is audited. A workspace hold stops it.

## Limits, scanning, encryption and export (added in version 0.7.1)

One workspace filling the store. Documents and uploaded bytes are limited per workspace, counted under a lock. What remains: an admin can raise their own limit, and derived data (passages, index entries) isn't counted. Tests: `tests/test_limits_scan_sealed.py`.

Malware in an upload. With ClamAV configured, a file is scanned before the parser sees it, a rejected file can't be downloaded, and a file waits if the scanner is down. Off by default, tested against a stand-in only, and no scanner finds everything.

Files read from the store or its backups. With a key set, new files are sealed with AES-256-GCM and bound to their names. A swapped or plain object where a sealed one was recorded is refused. What remains: files stored before, the database, the index, and whoever can read the server's environment. Tests: `tests/test_sealed.py`.

Personal data going unnoticed. Managers of a document are told how many e-mail addresses, phone numbers, card numbers and IBANs it seems to hold. This is a hint and protects nothing by itself.

A formula in the exported audit log. Cells that start like a formula get a leading quote, and each download is audited. Tests: `tests/test_limits_scan_sealed.py`.

## Provider groups, service accounts and sign-up (added in version 0.8.0)

Stale access after someone leaves a team. Linked groups follow the person's newest token, an older token can't undo a newer one, and keys of people in linked groups need a sign-in within 24 hours. What remains: a change waits for the next token, and a provider that leaves the list out without the `groups_listed` marker changes nothing. Tests: `tests/test_identity_sync.py`.

A provider group widening access. Only an admin links a group, linking and unlinking empty it, and the claim is read only from a token the API has already verified. What remains: whoever manages groups at the provider now manages access in every linked group, and someone whose tokens stop listing groups keeps them in the browser until the provider refuses them.

Learning who is in which provider group. An admin of any workspace a person has joined can link a group to a name and see whether they appear, and invitations are accepted without asking. `ATLAS_GROUP_LINK_WORKSPACES` limits who can link; by default anyone who runs a workspace can.

A program with a person's rights. Service accounts give a program its own identity with only what is shared with it. What remains: that includes everything shared with the whole workspace, and an admin who leaves may still hold a copy of a key they made, so revoke those.

Open sign-up. Off by default. A registered person has no access to any workspace until invited, and an invitation attaches only to a verified address. What remains: they can create up to ten workspaces of their own, and use the server's answer model within the question limits, so don't turn it on for a public server with a paid model and no spending cap.

## Connectors (added in version 0.9.0)

A source widening access. Readers are matched by verified address only, nothing can grant to everyone, owning a synced document gives no access, and sharing can't be edited in Atlas. New readers never get an older file, and a mistake in the permissions file can't widen access. What remains: whoever can write `permissions.json` decides who reads those documents. Tests: `tests/test_connectors.py`.

A reader who has left. Removing them at the source takes effect on the next run, and their API keys stop after a day without a sign-in. What remains: someone removed only at the identity provider keeps their place in the file until the source drops them.

A broken source deleting or exposing documents. A missing marker, an unreadable folder or a bad permissions file changes nothing, and mass removal waits for an admin. What remains: documents keep their last access while the source is broken.

A path reaching outside the folder. Paths come from the operator, links are refused when listing and again when reading, and only the sources directory is mounted, read only.

Hostile files arriving without a person. Synced files go through the same size, type, parser-sandbox and storage limits as uploads.

## Slack (added in version 0.9.1)

Chat reaching people outside the channel. Readers are the channel's members with a verified address in the workspace, direct messages are never read, and the app sees only channels it was invited to. What remains: anyone who joins a channel reads its history here, as in Slack, so whoever can add people to channels controls who that is. Tests: `tests/test_slack.py`.

A deleted or edited message staying behind. A day that loses text is replaced and the old document purged. What remains: it lasts until the next run, it stays under a legal hold, and backups keep it until they are replaced. When more than a fifth of a source's days disappear at once, nobody can read them but they stay stored until an admin confirms the removal; in a source with fewer than five days, one is enough.

The Slack token. Only the maintenance service gets it, its scopes only read, and it isn't logged or shown. What remains: whoever has it can read every channel the app is in.

Instructions hidden in a message. Chat is treated as any other document. What remains: the same as for documents, and more people can write to a channel than to a shared folder.

Sending chat to a hosted model. Slack's policy may count that as sharing. The operator chooses the model, and the default is a local one.

## A server (added in version 1.0.0)

Reaching more than the app. Only Caddy publishes ports, and it passes on the app, the API, `/mcp`, the realm's sign-in pages and the account page. A path with a `;` is refused, since proxies and application servers read it differently. CI checks the published ports and tries the closed addresses. What remains: anything on the server or its Docker network reaches every service, mostly without TLS.

Guessing passwords. Keycloak's brute force protection is on, the realm asks for twelve characters, and there are no demo accounts or password sign-in for scripts. What remains: no second factor is required. People can add one on their account page, which is reachable from outside; require it in the realm if the data calls for it.

`/metrics` telling too much. It is off without a token, isn't passed on by Caddy, and holds numbers and fixed words only. What remains: whoever has the token learns how busy the server is and how many workspaces and documents it has.

Backups. They hold everything, unencrypted apart from files stored sealed. What remains: protecting the folder and its copies is the operator's job.

