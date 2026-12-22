# ADR 0003: Document access model

Status: accepted (2026-12-22)

Decision: four roles (workspace admin, knowledge manager, employee, auditor). Document grants are allow-only, to a user, a group or an everyone-in-workspace principal, with permissions read, manage and own. New documents are private to the uploader. Admins manage access but have no implicit read of content; self-granting is allowed and audited. Auditors see metadata and access decisions, never answer or conversation text. Break-glass access is post-MVP.

Enforcement: each chunk carries its allowed principals and every query filters on them inside the search request. Surviving chunk IDs are rechecked against Postgres before reranking and generation, so a revoke applies immediately even if the index lags.

Rules as built in Phase 1 (each has a test):
- Admins manage access by role: they can view and change a document's sharing and delete it, but `GET /documents/{id}` stays 404 until they grant themselves read, which is audited with the principals added and removed. They cannot make themselves the owner, because that would be a back door to content.
- Auditors can view who has access to a document (access decisions) and nothing else. They cannot change sharing and never appear as readers.
- Sharing with the whole workspace is limited to the owner and admins. A manage grantee can share with people and groups only.
- Hidden documents return 404 and readable-but-not-manageable documents return 403. Both denials write an `access.denied` audit event, in a separate transaction because the request's own transaction rolls back.
- Removing a member, or changing them to auditor or employee, is blocked while they own live documents. Their direct grants are deleted in the same transaction, so a later re-invite starts clean. Soft-deleted documents pass to the acting admin so the foreign key does not block removal.
