# ADR 0009: One transaction per request, committed before the response

Status: accepted (2026-12-23)

Decision: every authenticated request runs in one database transaction, scoped to the caller's user and workspace with transaction-local settings (`app.user_id`, `app.tenant_id`). Routes declare the session with `Depends(get_db, scope="function")`, so FastAPI commits when the handler returns and before the response is sent.

Why: with the default dependency scope, FastAPI runs the code after `yield` once the response has gone out. A revoke could then return 200 before it applied, and a failed commit would still report success. In-process test clients wait for the whole app to finish, so they cannot see this. The ordering was checked against a real server by alternating an ACL change and a read by another user 25 times with no stale read.

Consequence: denials that should be audited are recorded in a second transaction by `get_db` when it sees a `ProblemError` marked `audit`, because the request's own transaction rolls back.
