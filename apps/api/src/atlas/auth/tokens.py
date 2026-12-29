"""OIDC access-token validation. Identity only: roles and tenants never come from claims."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import jwt
from jwt import PyJWKClient

# Asymmetric algorithms only. "none" and shared-secret algorithms are never accepted.
ALLOWED_ALGORITHMS = ["RS256", "RS384", "RS512", "ES256", "ES384"]


class InvalidToken(Exception):
    """Raised for any token problem. The message is for logs, never for clients."""


@dataclass(frozen=True)
class Claims:
    subject: str
    email: str
    email_verified: bool
    name: str
    issued_at: datetime
    # None when the token doesn't say which groups the person is in. Empty means in none.
    groups: tuple[str, ...] | None = None


def _groups(payload: dict[str, Any]) -> tuple[str, ...] | None:
    """A provider that leaves `groups` out for someone in none says so with `groups_listed`."""
    found = payload.get("groups")
    if isinstance(found, str):  # some providers send a single group this way
        found = [found]
    if not isinstance(found, list):
        # With the marker, what can't be read is none: keeping old groups would be worse.
        return () if payload.get("groups_listed") is True else None
    return tuple(g.removeprefix("/") for g in found if isinstance(g, str))


KeyResolver = Callable[[str], Any]


class TokenVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        jwks_url: str = "",
        key_resolver: KeyResolver | None = None,
    ) -> None:
        self._issuer = issuer
        self._audience = audience
        if key_resolver is not None:
            self._resolve = key_resolver
        else:
            client = PyJWKClient(jwks_url, cache_keys=True, lifespan=600, timeout=3)
            self._resolve = lambda token: client.get_signing_key_from_jwt(token).key

    def verify(self, token: str) -> Claims:
        try:
            key = self._resolve(token)
            payload = jwt.decode(
                token,
                key,
                algorithms=ALLOWED_ALGORITHMS,
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
                leeway=10,
            )
        except Exception as exc:  # noqa: BLE001 - every failure is an invalid token
            raise InvalidToken(type(exc).__name__) from exc
        email = str(payload.get("email", ""))
        if not email:
            raise InvalidToken("missing email claim")
        return Claims(
            subject=str(payload["sub"]),
            email=email,
            email_verified=payload.get("email_verified") is True,  # "false" is not
            name=str(payload.get("name") or payload.get("preferred_username") or ""),
            issued_at=datetime.fromtimestamp(payload["iat"], UTC),
            groups=_groups(payload),
        )
