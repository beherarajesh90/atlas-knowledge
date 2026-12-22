import time

import jwt
import pytest

from atlas.auth.tokens import InvalidToken, TokenVerifier
from conftest import AUDIENCE, ISSUER


def test_valid_token_yields_claims(verifier: TokenVerifier, make_token) -> None:  # type: ignore[no-untyped-def]
    claims = verifier.verify(make_token("alice"))
    assert claims.email == "alice@example.test" and claims.email_verified


@pytest.mark.parametrize(
    "kwargs",
    [{"audience": "other-api"}, {"issuer": "http://evil.test/realms/atlas"}, {"expires_in": -120}],
)
def test_wrong_audience_issuer_or_expired_is_rejected(
    verifier: TokenVerifier,
    make_token,  # type: ignore[no-untyped-def]
    kwargs: dict[str, object],
) -> None:
    with pytest.raises(InvalidToken):
        verifier.verify(make_token("alice", **kwargs))


def test_unsigned_token_is_rejected(verifier: TokenVerifier) -> None:
    now = int(time.time())
    forged = jwt.encode(
        {"sub": "x", "email": "a@b.c", "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 99},
        key=None,
        algorithm="none",
    )
    with pytest.raises(InvalidToken):
        verifier.verify(forged)


def test_algorithm_confusion_is_rejected(verifier: TokenVerifier, rsa_key) -> None:  # type: ignore[no-untyped-def]
    """A token signed with HS256 using the public key as the secret must not verify."""
    from cryptography.hazmat.primitives import serialization

    public_pem = rsa_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    now = int(time.time())
    payload = {
        "sub": "x",
        "email": "a@b.c",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 99,
    }
    # PyJWT refuses to build this with a PEM key; build the HMAC token by hand instead.
    import base64
    import hashlib
    import hmac
    import json

    def b64(b: bytes) -> bytes:
        return base64.urlsafe_b64encode(b).rstrip(b"=")

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    sig = b64(hmac.new(public_pem, head + b"." + body, hashlib.sha256).digest())
    with pytest.raises(InvalidToken):
        verifier.verify((head + b"." + body + b"." + sig).decode())


def test_token_without_email_is_rejected(verifier: TokenVerifier, rsa_key) -> None:  # type: ignore[no-untyped-def]
    now = int(time.time())
    token = jwt.encode(
        {"sub": "x", "iss": ISSUER, "aud": AUDIENCE, "iat": now, "exp": now + 99},
        rsa_key,
        algorithm="RS256",
    )
    with pytest.raises(InvalidToken):
        verifier.verify(token)
