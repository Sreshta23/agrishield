"""JWT verification for Supabase Auth / OIDC access tokens.

Verified: signature (JWKS for RS256/ES256, or the legacy Supabase HS256 secret), `iss`, `aud`, `exp`,
`iat`, and a UUID `sub`. Role, email and app_metadata claims in the token are deliberately ignored
for authorization; roles come from PostgreSQL.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from functools import lru_cache

import jwt
from jwt import PyJWKClient

from ..config import Settings

ASYMMETRIC_ALGS = ["RS256", "ES256"]
LEEWAY_SECONDS = 30
MAX_TOKEN_LENGTH = 8192


class TokenError(Exception):
    """Token rejected. ``reason`` is safe to log; never include the token itself."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class VerifiedToken:
    subject: uuid.UUID
    issuer: str
    expires_at: int
    display_name: str | None
    email: str | None = None


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> PyJWKClient:
    return PyJWKClient(url, cache_keys=True, lifespan=3600, timeout=5)


def verify_access_token(token: str, settings: Settings) -> VerifiedToken:
    if not token or len(token) > MAX_TOKEN_LENGTH:
        raise TokenError("malformed")
    try:
        header = jwt.get_unverified_header(token)
        unverified = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError as exc:
        raise TokenError("malformed") from exc

    alg = header.get("alg")
    issuer = unverified.get("iss")
    dev_issuer = settings.DEV_ISSUER

    if settings.allows_dev_login and issuer == dev_issuer:
        if alg != "HS256" or not settings.dev_signing_secret:
            raise TokenError("bad_algorithm")
        key: object = settings.dev_signing_secret
        algorithms = ["HS256"]
        expected_issuer = dev_issuer
    elif settings.jwt_issuer and issuer == settings.jwt_issuer:
        expected_issuer = settings.jwt_issuer
        if alg in ASYMMETRIC_ALGS and settings.jwks_url:
            try:
                key = _jwks_client(settings.jwks_url).get_signing_key_from_jwt(token).key
            except jwt.PyJWKClientConnectionError as exc:
                raise TokenError("jwks_unavailable") from exc
            except jwt.PyJWTError as exc:
                raise TokenError("unknown_key") from exc
            algorithms = [alg]
        elif alg == "HS256" and settings.jwt_hs256_secret:
            key = settings.jwt_hs256_secret
            algorithms = ["HS256"]
        else:
            raise TokenError("bad_algorithm")
    else:
        raise TokenError("bad_issuer")

    try:
        claims = jwt.decode(
            token,
            key=key,  # type: ignore[arg-type]
            algorithms=algorithms,
            audience=settings.jwt_audience,
            issuer=expected_issuer,
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("expired") from exc
    except jwt.InvalidAudienceError as exc:
        raise TokenError("bad_audience") from exc
    except jwt.InvalidIssuerError as exc:
        raise TokenError("bad_issuer") from exc
    except jwt.ImmatureSignatureError as exc:
        raise TokenError("not_yet_valid") from exc
    except jwt.InvalidSignatureError as exc:
        raise TokenError("bad_signature") from exc
    except jwt.PyJWTError as exc:
        raise TokenError("invalid") from exc

    if claims["iat"] > time.time() + LEEWAY_SECONDS:
        raise TokenError("not_yet_valid")
    try:
        subject = uuid.UUID(str(claims["sub"]))
    except ValueError as exc:
        raise TokenError("bad_subject") from exc

    meta = claims.get("user_metadata") if isinstance(claims.get("user_metadata"), dict) else {}
    name = meta.get("full_name") or meta.get("name") or claims.get("name")
    display_name = str(name)[:120] if isinstance(name, str) and name.strip() else None
    email = claims.get("email")
    return VerifiedToken(
        subject=subject,
        issuer=expected_issuer,
        expires_at=int(claims["exp"]),
        display_name=display_name,
        email=email[:320] if isinstance(email, str) and "@" in email else None,
    )


def issue_dev_token(settings: Settings, subject: uuid.UUID, ttl_seconds: int = 3600) -> str:
    """Issue a locally-signed token. Only callable when dev login is enabled (development, test, demo; never in staging/prod)."""
    if not settings.allows_dev_login or not settings.dev_signing_secret:
        raise RuntimeError("dev login is disabled")
    now = int(time.time())
    payload = {
        "iss": settings.DEV_ISSUER,
        "aud": settings.jwt_audience,
        "sub": str(subject),
        "iat": now,
        "exp": now + ttl_seconds,
        # Present only to prove it is ignored: authorization never reads token roles.
        "role": "authenticated",
    }
    return jwt.encode(payload, settings.dev_signing_secret, algorithm="HS256")
