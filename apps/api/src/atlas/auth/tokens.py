"""OIDC access-token validation. Identity only: roles and tenants never come from claims."""

from collections.abc import Callable
from dataclasses import dataclass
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
            email_verified=bool(payload.get("email_verified", False)),
            name=str(payload.get("name") or payload.get("preferred_username") or ""),
        )
