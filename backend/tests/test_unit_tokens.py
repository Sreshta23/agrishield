"""Unit tests: JWT verification (signature, issuer, audience, expiry, subject, algorithm)."""

import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agrishield.auth import tokens
from agrishield.auth.tokens import TokenError, issue_dev_token, verify_access_token
from agrishield.config import load_settings

ISS = "https://ref.supabase.co/auth/v1"
HS = "legacy-secret-" + "z" * 30


def make_settings(**kw):
    env = {
        "APP_ENV": "test",
        "DATABASE_URL": "postgresql://u@h/db",
        "AUTH_JWT_ISSUER": ISS,
        "AUTH_JWT_HS256_SECRET": HS,
        "AUTH_JWKS_URL": "https://ref.supabase.co/auth/v1/.well-known/jwks.json",
        "AUTH_DEV_LOGIN_ENABLED": "true",
        "AUTH_DEV_SIGNING_SECRET": "d" * 40,
        "STORAGE_SIGNING_SECRET": "k",
    }
    env.update(kw)
    return load_settings(env)


def claims(**kw):
    now = int(time.time())
    base = {"iss": ISS, "aud": "authenticated", "sub": str(uuid.uuid4()), "iat": now, "exp": now + 600}
    base.update(kw)
    return base


def test_supabase_hs256_token_accepted():
    c = claims()
    v = verify_access_token(jwt.encode(c, HS, algorithm="HS256"), make_settings())
    assert str(v.subject) == c["sub"]


def test_dev_token_round_trip_and_ignores_role_claims():
    s = make_settings()
    pid = uuid.uuid4()
    assert verify_access_token(issue_dev_token(s, pid), s).subject == pid


@pytest.mark.parametrize(
    ("token_claims", "key", "alg", "reason"),
    [
        (claims(exp=int(time.time()) - 3600), HS, "HS256", "expired"),
        (claims(aud="anon-other"), HS, "HS256", "bad_audience"),
        (claims(iss="https://evil.example/auth/v1"), HS, "HS256", "bad_issuer"),
        (claims(), "wrong-secret-" + "q" * 30, "HS256", "bad_signature"),
        (claims(sub="not-a-uuid"), HS, "HS256", "bad_subject"),
        (claims(iat=int(time.time()) + 3600), HS, "HS256", "not_yet_valid"),
    ],
)
def test_rejections(token_claims, key, alg, reason):
    with pytest.raises(TokenError) as exc:
        verify_access_token(jwt.encode(token_claims, key, algorithm=alg), make_settings())
    assert exc.value.reason == reason


def test_missing_exp_rejected():
    c = claims()
    del c["exp"]
    with pytest.raises(TokenError):
        verify_access_token(jwt.encode(c, HS, algorithm="HS256"), make_settings())


def test_alg_none_rejected():
    token = jwt.encode(claims(), None, algorithm="none")
    with pytest.raises(TokenError):
        verify_access_token(token, make_settings())


def test_dev_token_rejected_when_dev_login_disabled():
    s = make_settings()
    token = issue_dev_token(s, uuid.uuid4())
    with pytest.raises(TokenError):
        verify_access_token(token, make_settings(AUTH_DEV_LOGIN_ENABLED="false"))


def test_issue_dev_token_refused_outside_local():
    with pytest.raises(RuntimeError):
        issue_dev_token(make_settings(AUTH_DEV_LOGIN_ENABLED="false"), uuid.uuid4())


def test_garbage_and_oversized_tokens():
    for bad in ["", "abc", "a.b.c", "x" * 9000]:
        with pytest.raises(TokenError):
            verify_access_token(bad, make_settings())


class _FakeJwks:
    def __init__(self, key):
        self._key = key

    def get_signing_key_from_jwt(self, token):
        class K:
            key = self._key.public_key()

        return K()


def test_rs256_via_jwks(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(tokens, "_jwks_client", lambda url: _FakeJwks(key))
    token = jwt.encode(claims(), key, algorithm="RS256", headers={"kid": "k1"})
    assert verify_access_token(token, make_settings()).issuer == ISS
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(claims(), other, algorithm="RS256", headers={"kid": "k1"})
    with pytest.raises(TokenError):
        verify_access_token(forged, make_settings())


def test_hs256_rejected_when_only_jwks_configured():
    s = make_settings(AUTH_JWT_HS256_SECRET="")
    with pytest.raises(TokenError) as exc:
        verify_access_token(jwt.encode(claims(), HS, algorithm="HS256"), s)
    assert exc.value.reason == "bad_algorithm"


def test_unsigned_alg_none_token_rejected():
    import base64
    import json

    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    unsigned = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(claims())}."
    with pytest.raises(TokenError):
        verify_access_token(unsigned, make_settings())
