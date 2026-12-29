"""Request authentication and tenant context.

Order of trust: the bearer token proves who the caller is. The X-Tenant-ID header only says which
workspace they want to act in, and is accepted only if Postgres shows an active membership.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import structlog
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from atlas.audit import audit_separately
from atlas.auth.tokens import InvalidToken, TokenVerifier
from atlas.config import Settings, get_settings
from atlas.db.session import request_session
from atlas.errors import ProblemError, not_found

log = structlog.get_logger()
_bearer = HTTPBearer(auto_error=False)


def get_engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.engine
    return engine


def get_verifier(request: Request, settings: Settings = Depends(get_settings)) -> TokenVerifier:
    verifier: TokenVerifier | None = getattr(request.app.state, "verifier", None)
    if verifier is None:
        verifier = TokenVerifier(
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience,
            jwks_url=settings.oidc_jwks_url,
        )
        request.app.state.verifier = verifier
    return verifier


@dataclass(frozen=True)
class Identity:
    user_id: uuid.UUID
    email: str


@dataclass(frozen=True)
class RequestContext:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    role: str
    request_id: str | None


def _unauthorized() -> ProblemError:
    return ProblemError(
        401,
        "unauthorized",
        "Authentication required",
        "Provide a valid bearer token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_identity(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    verifier: TokenVerifier = Depends(get_verifier),
    engine: AsyncEngine = Depends(get_engine),
) -> Identity:
    if creds is None:
        raise _unauthorized()
    try:
        # Fetching signing keys is blocking I/O, so keep it off the event loop.
        claims = await asyncio.to_thread(verifier.verify, creds.credentials)
    except InvalidToken as exc:
        log.info("token_rejected", reason=str(exc))
        raise _unauthorized() from exc
    # Service accounts have subjects of this shape, and nobody signs in as one.
    if claims.subject.startswith("service:"):
        raise _unauthorized()

    async with request_session(engine) as session:
        user_id = (
            await session.execute(
                text("SELECT atlas_resolve_user(:s, :e, :n)"),
                {"s": claims.subject, "e": claims.email, "n": claims.name},
            )
        ).scalar_one()
    async with request_session(engine, user_id=user_id) as session:
        status = (
            await session.execute(text("SELECT status FROM users WHERE id = app_user()"))
        ).scalar_one()
        if status != "active":
            raise _unauthorized()
        # Synced permissions name people by address, so only a verified one counts. An older
        # token can't bring back what a newer one took away.
        await session.execute(
            text(
                "UPDATE users SET verified_email = CAST(:e AS text), verified_email_at = :at"
                " WHERE id = app_user() AND (verified_email_at IS NULL OR verified_email_at <= :at)"
                " AND (verified_email_at IS DISTINCT FROM :at"
                " OR verified_email IS DISTINCT FROM CAST(:e AS text))"
            ),
            {
                "e": claims.email.lower() if claims.email_verified else None,
                "at": claims.issued_at,
            },
        )
        # Invitations attach only to an email the IdP has verified.
        if claims.email_verified:
            await session.execute(text("SELECT atlas_claim_invites(:e)"), {"e": claims.email})
        # After the invitations, so that a first sign-in gets its groups from the same token.
        # Someone invited while signed in gets them with their next token.
        if claims.groups is not None:
            await session.execute(
                text("SELECT atlas_sync_groups(:g, :at)"),
                {"g": list(claims.groups), "at": claims.issued_at},
            )
    return Identity(user_id=user_id, email=claims.email)


async def get_context(
    request: Request,
    identity: Identity = Depends(get_identity),
    engine: AsyncEngine = Depends(get_engine),
    x_tenant_id: str | None = Header(default=None),
) -> RequestContext:
    try:
        tenant_id = uuid.UUID(x_tenant_id or "")
    except ValueError:
        raise ProblemError(
            400, "tenant_required", "Workspace required", "Send a valid X-Tenant-ID header."
        ) from None
    async with request_session(engine, user_id=identity.user_id) as session:
        row = (
            await session.execute(
                text(
                    "SELECT role FROM tenant_memberships"
                    " WHERE tenant_id = :t AND user_id = app_user() AND status = 'active'"
                ),
                {"t": tenant_id},
            )
        ).first()
    if row is None:
        # Not a member and nonexistent look the same to the caller.
        raise not_found("workspace")
    return RequestContext(
        user_id=identity.user_id,
        tenant_id=tenant_id,
        role=row[0],
        request_id=getattr(request.state, "request_id", None),
    )


async def get_db(
    request: Request,
    ctx: RequestContext = Depends(get_context),
    engine: AsyncEngine = Depends(get_engine),
) -> AsyncIterator[AsyncSession]:
    """One transaction per request, scoped to the caller's user and workspace.

    Routes must declare it as ``DB`` (scope="function") so the transaction commits before the
    response is sent. With the default scope FastAPI would run this cleanup after the response
    goes out, which could report success for a change that then fails to commit.

    Authorization denials marked ``audit`` are recorded in a separate transaction, because this
    one rolls back.
    """
    try:
        async with request_session(engine, user_id=ctx.user_id, tenant_id=ctx.tenant_id) as session:
            yield session
    except ProblemError as exc:
        if exc.audit:
            doc_id = request.path_params.get("document_id")
            await audit_separately(
                engine,
                tenant_id=ctx.tenant_id,
                actor_id=ctx.user_id,
                action="access.denied",
                resource_type="document" if doc_id else "workspace",
                resource_id=str(doc_id) if doc_id else None,
                correlation_id=ctx.request_id,
                detail={
                    "method": request.method,
                    "route": request.scope["route"].path if "route" in request.scope else "",
                    "status": exc.status,
                },
            )
        raise


DB = Depends(get_db, scope="function")
