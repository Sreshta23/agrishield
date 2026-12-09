"""APP_ENV=demo: a public demonstration deployment.

It is hardened like production (TLS to the database, explicit CORS allowlist, private object storage, real imagery
only), but keeps the one-click demo roles and runs the experimental models, which stay labelled as not evidence.
"""

import dataclasses
import uuid

import pytest

from agrishield.auth.tokens import issue_dev_token, verify_access_token
from agrishield.config import ConfigError, load_settings
from agrishield.pipeline.providers.base import ProviderPermanentError
from agrishield.pipeline.registry import get_preview_model, get_provider, get_severity_model

DEMO = {
    "APP_ENV": "demo",
    "DATABASE_URL": "postgresql://u:p@db.example:5432/postgres?sslmode=require",
    "AUTH_JWT_ISSUER": "https://ref.supabase.co/auth/v1",
    "AUTH_JWKS_URL": "https://ref.supabase.co/auth/v1/.well-known/jwks.json",
    "AUTH_DEV_LOGIN_ENABLED": "true",
    "AUTH_DEV_SIGNING_SECRET": "s" * 40,
    "STORAGE_BACKEND": "supabase",
    "SUPABASE_URL": "https://ref.supabase.co",
    "SUPABASE_SERVICE_ROLE_KEY": "server-side-only",
    "CORS_ALLOWED_ORIGINS": "https://agrishield.example",
    "IMAGERY_PROVIDER": "earthengine",
    "GEE_PROJECT": "agrishield-demo",
}


def test_demo_config_is_hardened_but_allows_demo_login():
    s = load_settings(DEMO)
    assert s.is_production_like  # TLS, CORS, storage and HSTS rules apply
    assert s.allows_dev_login
    assert s.allows_experimental_models
    assert "server-side-only" not in repr(s)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"STORAGE_BACKEND": "local", "STORAGE_SIGNING_SECRET": "k"}, "Local object storage"),
        ({"DATABASE_URL": "postgresql://u:p@db.example/postgres?sslmode=disable"}, "sslmode"),
        ({"CORS_ALLOWED_ORIGINS": "*"}, "CORS"),
        ({"IMAGERY_PROVIDER": "fixture"}, "fixture"),
    ],
)
def test_demo_keeps_production_guards(override, message):
    with pytest.raises(ConfigError, match=message):
        load_settings({**DEMO, **override})


def test_staging_and_production_still_refuse_demo_login():
    for env in ("staging", "production"):
        with pytest.raises(ConfigError, match="AUTH_DEV_LOGIN_ENABLED"):
            load_settings({**DEMO, "APP_ENV": env})
        s = load_settings({**DEMO, "APP_ENV": env, "AUTH_DEV_LOGIN_ENABLED": "false"})
        assert not s.allows_dev_login and not s.allows_experimental_models


def test_demo_tokens_are_issued_and_verified():
    s = load_settings(DEMO)
    subject = uuid.uuid4()
    assert verify_access_token(issue_dev_token(s, subject), s).subject == subject


def test_dev_token_from_demo_is_rejected_by_production():
    token = issue_dev_token(load_settings(DEMO), uuid.uuid4())
    prod = dataclasses.replace(load_settings(DEMO), app_env="production")
    with pytest.raises(Exception):  # noqa: B017 - any verification failure is acceptable
        verify_access_token(token, prod)


def test_demo_allows_the_preview_layer_settings():
    s = load_settings({**DEMO, "ML_PREVIEW_CHECKPOINT": "c.pt", "ML_PREVIEW_REPORT": "r.json"})
    assert s.ml_preview_checkpoint == "c.pt"
    assert get_preview_model(s) is None  # missing files: skipped, never fatal


def test_demo_refuses_the_synthetic_provider_at_runtime():
    s = dataclasses.replace(load_settings(DEMO), imagery_provider="fixture")
    with pytest.raises(ProviderPermanentError):
        get_provider(s, None)


def test_demo_uses_unapproved_rf_model(monkeypatch):
    import agrishield.pipeline.registry as registry

    class Unapproved:
        approval_status = "pending_client_review"

    monkeypatch.setattr(registry, "_load_severity", lambda *_: Unapproved())
    s = load_settings({**DEMO, "RF_SEVERITY_MODEL": "m.joblib", "RF_SEVERITY_REPORT": "r.json"})
    assert isinstance(get_severity_model(s), Unapproved)
    prod = dataclasses.replace(s, app_env="production", dev_login_enabled=False)
    assert get_severity_model(prod) is None  # production still needs an approved report


def test_pasted_values_with_trailing_newlines_are_trimmed():
    """Dashboard pastes often carry a trailing newline; it must never reach an HTTP header or a URL."""
    s = load_settings(
        {
            **DEMO,
            "SUPABASE_URL": " https://ref.supabase.co\n",
            "SUPABASE_SERVICE_ROLE_KEY": "service-key\r\n",
        }
    )
    assert s.supabase_url == "https://ref.supabase.co"
    assert s.supabase_service_role_key == "service-key"
