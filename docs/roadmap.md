# Roadmap after version 0.1.0

Version 0.1.0 is released. This roadmap covers what comes next, in stages. Each stage gets its own written design, tests, an ADR for each decision that needs one, a green CI run and a release tag. Later stages can change when the results of earlier ones come in.

Related: `docs/rag-concepts-roadmap.md` maps a set of RAG foundations notes to the project and explains the measurement ideas in more detail.

## Stage 1: Many kinds of files (versions 0.2.0, 0.2.1 and 0.2.2, built)

Version 0.1.0 accepted Markdown, plain text, PDF and Word (.docx). Version 0.2.0 added the formats below except images and scanned PDFs, and 0.2.1 added those. The designs are in `docs/design/0.2-file-types.md` and `docs/design/0.2.1-images-and-scans.md`, and the decisions are in ADRs 0014 to 0017. Version 0.2.2 added descriptions of charts and diagrams by a vision model (`docs/design/0.2.2-image-descriptions.md`, ADR 0018), off until a workspace admin turns them on.

- HTML files: remove scripts, navigation and styling, keep headings and text, and drop text hidden from view (a known way to slip instructions to a model).
- Web pages by URL: fetch the page and ingest it as a document that keeps its address and fetch date. Refuse private and internal addresses, check again after every redirect, and cap size, time and redirects. No cookies or logins. This guards against server-side request forgery.
- Excel and CSV: one section per sheet, rows grouped into chunks with the header row repeated on each one. Search finds rows well and is poor at totals, so sums wait for the calculator tool in stage 3.
- PowerPoint: one section per slide, including speaker notes.
- Smaller formats: JSON, email (.eml) and source code files.
- Images and scanned PDFs, as a second pass: text recognition (OCR) for text inside images and for scans. Optionally, a vision model describes charts and diagrams. Those descriptions are labelled as machine-written, and the step is opt-in per workspace because it sends the image to a model.
- Libraries: small format-specific parsers by default. Docling (the original spec's suggestion) is an optional setting for scans, images and complex tables, because it adds gigabytes of dependencies.
- Parser sandbox: parsers run in a separate process with no network and strict memory and time limits. This closes a gap listed in the threat model.
- Still refused: unknown types and archives such as zip files, with a clear reason.
- An "extracted text" view on the document panel (not the Processing page, which admins can open without being allowed to read content), so people can check what was extracted before trusting search.
- Tests: sample files for every format, plus evaluation questions that can only be answered from a spreadsheet table, a slide note or text inside an image.

Permissions work the same for every format: a URL or a spreadsheet is shared and filtered like a PDF.

## Stage 2: Measured retrieval (versions 0.3.0 to 0.3.3)

Design for 0.3.0: `docs/design/0.3-measured-retrieval.md`.

Version 0.3.0, the measurement release (built; results and the default-backend decision in ADR 0019). Keyword-search time was not measured, and the second Qdrant keyword route was not built:

- A synthetic corpus of 50,000 to 200,000 chunks with realistic permissions, embedded with the real model, and held-out queries.
- Approximate search against exact search: recall@K, using a brute-force reference.
- Recall and latency when a user can see 100%, 25%, 10% and 1% of the corpus, with a record of whether the engine used its graph or an exact scan. This is the permission-aware result that is specific to this project.
- HNSW settings (`m`, `ef_construction`, search effort) swept and recorded in an ADR with the numbers.
- Memory cost per chunk, and a test of each engine's compression options.
- A second search backend, Qdrant, behind the same index interface as OpenSearch. The permission tests and the adversarial suite run against both backends. Both are benchmarked for recall against exact search, filtered recall, latency percentiles, memory, build time and operating weight. A rule for choosing the default is written before the numbers are taken, and an ADR records the result.

Version 0.3.1 (built): Qdrant became the default engine for its smaller memory footprint, with an API key (ADR 0020).

Version 0.3.2, the quality release (built; design in `docs/design/0.3.2-quality.md`, decision in ADR 0021):

- A harder evaluation set (v4) scored on passages, half of it held back, with a model-judged faithfulness score next to the string checks.
- PDF running headers and footers kept once, and tables that keep their column names.
- A reranker after the permission filter.
- Query rewriting for follow-up questions.

Version 0.3.3 (built; decision in ADR 0023, `docs/design/0.3.3-context.md`), for what 0.3.2 deferred:

- Contextual retrieval: a short per-chunk sentence about where it sits in its document, indexed in both BM25 and vector search, optional per workspace.
- Parent and child chunks, and sweeps over how many passages to send (the per-document limit first) and passage order.

## Stage 3: Agentic mode (version 0.4.0)

Design: `docs/design/0.4.0-research-mode.md`. Built in version 0.4.0 (ADR 0024), without the LangChain retriever. It did not beat one wide search by enough to pass its own rule, so it is off by default; the numbers are in `evals/results/v6/README.md`.

A mode that plans, searches several times, reads, and combines documents before answering, with a visible trace of its steps.

- A switch in three layers. The server decides whether the mode exists. An admin turns it on per workspace, off by default, with limits on steps, time and spend per question. If both allow it, a switch next to the question box lets each person choose per question.
- Proposed: a small LangChain retriever over the permission-checked search, so LangChain and LangGraph applications can use Atlas.
- Tools: search, read a section or neighbouring passages, list document titles the caller may see, and a calculator for numbers found in tables. Every tool goes through the same permission-checked path as search.
- A hidden document is never mentioned, even when it would have helped.
- Instructions planted in a document can waste budget but cannot widen what the agent may read. The adversarial suite gets cases for this.
- If the model fails at calling tools, the answer falls back to the normal mode and says so.
- A trace under the answer: "Searched leave policy, read section 3, searched contractors, wrote answer".
- Agentic answers are counted separately in usage and the audit log.
- Evaluation against the improved single-shot baseline on multi-document cases, reporting pass rate, time and cost. It needs a stronger hosted model than the local 4B one, so a hosted route returns for this stage.

## Stage 4: Trust and product features (versions 0.5.0 to 0.5.3)

Five features that barely depend on each other, so each is designed and released on its own: the source viewer in 0.5.0, collections and scoped questions in 0.5.1, certified answers with document freshness in 0.5.2, and the feedback loop in 0.5.3.

- Source viewer: click a citation and the original opens at the right page with the passage highlighted.
- Collections and scoped questions: tag documents into collections and ask within one or more of them, or within a single document.
- Certified answers: a knowledge manager approves an answer to a common question, and Atlas serves it marked as verified without calling the model.
- Feedback loop: a "content gaps" report of questions the documents could not answer, grouped by topic, and a one-click way to turn a thumbs-down into a regression case in the evaluation set.
- Document freshness: flag stale documents and prefer the newest version, noting when a policy changed.

## Stage 5: Integration and cost (version 0.6.0)

- An MCP server that exposes search and read as tools to other AI clients, with every call running as the signed-in person. This needs API keys or service accounts.
- Cost-aware model routing: a small model for simple questions, a stronger one for hard or agentic ones, chosen by retrieval confidence. Reported as pass rate and cost against a single-model setup.
- Multilingual retrieval: a multilingual embedding model and non-English questions in the evaluation set.
- An optional LLM trace view (Langfuse or similar) for latency and tokens per step.

## Stage 6: what was parked (versions 0.7.0 to 1.0.0)

Designed in `docs/design/0.7.0-data-safety.md` and `docs/design/0.8.0-to-1.0.0.md`.

- 0.7.0: proven permanent deletion, legal hold and retention.
- 0.7.1: upload limits, personal data hints, malware scanning, encryption of stored files, dependency scans, audit export.
- 0.8.0: sign-up, group sync from the sign-in token, service accounts.
- 0.9.0: a folder connector with mirrored permissions.
- 0.9.1: a Slack connector that reads an export or a workspace. It answers nothing inside Slack.
- 1.0.0: metrics, alerts, scheduled backups, the repository front page, a clean-clone test and a recorded walkthrough.

Not built, because they need accounts or services the project doesn't have, or are outside what one machine can prove: SharePoint and Google Drive connectors, Slack and Teams bots, SCIM, Kubernetes manifests and high availability, a metrics dashboard and a hosted demo.

## Left out on purpose

GraphRAG, because a corpus of 50 documents does not need it; an ADR will say so. Answer caching, because certified answers and routing give the cost benefit with fewer risks.

## Rules for every stage

- A written design comes before code.
- New tests, including new adversarial cases wherever access is involved.
- Honest limits written into the docs, as in version 0.1.0.
