"""API authentication and authorization boundaries (REQ-A1, role matrix in docs/02)."""

from __future__ import annotations

import time
import uuid

import jwt
import pytest

from .conftest import SQUARE, auth, make_tenant

pytestmark = pytest.mark.postgres
HS = "legacy-hs256-secret-for-tests-" + "y" * 16
ISS = "https://example-project.supabase.co/auth/v1"


def supabase_token(sub, **kw):
    now = int(time.time())
    claims = {
        "iss": ISS,
        "aud": "authenticated",
        "sub": str(sub),
        "iat": now,
        "exp": now + 300,
        "role": "authenticated",
        "app_metadata": {"role": "admin"},
    }
    claims.update(kw)
    return {"Authorization": "Bearer " + jwt.encode(claims, HS, algorithm="HS256")}


def test_health_and_readiness(client, pg):
    assert client.get("/healthz").json == {"status": "ok"}
    r = client.get("/readyz")
    assert r.status_code == 200 and r.json == {
        "status": "ready",
        "checks": {"database": "ok", "migrations": "current"},
    }


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer garbage"}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer "}],
)
def test_missing_or_malformed_token_401(client, pg, headers):
    r = client.get("/api/v1/me", headers=headers)
    assert r.status_code == 401 and r.json["error"]["request_id"]


def test_expired_and_wrong_issuer_tokens_401(client, pg):
    sub = uuid.uuid4()
    assert (
        client.get("/api/v1/me", headers=supabase_token(sub, exp=int(time.time()) - 600)).status_code == 401
    )
    assert (
        client.get("/api/v1/me", headers=supabase_token(sub, iss="https://evil/auth/v1")).status_code == 401
    )
    assert client.get("/api/v1/me", headers=supabase_token(sub, aud="other")).status_code == 401


def test_first_login_provisions_pending_profile_with_no_access(client, pg):
    sub = uuid.uuid4()
    h = supabase_token(sub)  # token claims an admin role in app_metadata: must be ignored
    me = client.get("/api/v1/me", headers=h)
    assert me.status_code == 200 and me.json["status"] == "pending" and me.json["memberships"] == []
    r = client.get("/api/v1/claims", headers=h)
    assert r.status_code == 403 and r.json["error"]["code"] == "account_pending"


def test_disabled_account_denied_everywhere(app, client, tenant):
    admin = auth(app, tenant.users["admin"], tenant.org_id)
    r = client.post(
        f"/api/v1/admin/profiles/{tenant.users['analyst']}/status", json={"status": "disabled"}, headers=admin
    )
    assert r.status_code == 200
    for path in ("/api/v1/me", "/api/v1/claims"):
        r = client.get(path, headers=auth(app, tenant.users["analyst"]))
        assert r.status_code == 403 and r.json["error"]["code"] == "account_disabled"


def test_admin_cannot_change_own_roles_or_status(app, client, tenant):
    admin = auth(app, tenant.users["admin"], tenant.org_id)
    me = tenant.users["admin"]
    assert (
        client.post(
            f"/api/v1/admin/profiles/{me}/roles", json={"role": "reviewer"}, headers=admin
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/admin/profiles/{me}/status", json={"status": "disabled"}, headers=admin
        ).status_code
        == 403
    )


def test_admin_grants_role_to_pending_user(app, client, tenant):
    sub = uuid.uuid4()
    client.get("/api/v1/me", headers=supabase_token(sub))  # provision pending
    admin = auth(app, tenant.users["admin"], tenant.org_id)
    r = client.post(f"/api/v1/admin/profiles/{sub}/roles", json={"role": "analyst"}, headers=admin)
    assert r.status_code == 200 and r.json["status"] == "active" and r.json["roles"] == ["analyst"]
    assert client.get("/api/v1/claims", headers=supabase_token(sub)).status_code == 200
    r = client.delete(f"/api/v1/admin/profiles/{sub}/roles/analyst", headers=admin)
    assert r.status_code == 200 and r.json["roles"] == []
    assert (
        client.get("/api/v1/claims", headers=supabase_token(sub)).status_code == 403
    )  # revoked takes effect


def test_non_admin_cannot_manage_roles(app, client, tenant):
    for role in ("analyst", "reviewer", "farmer"):
        r = client.post(
            f"/api/v1/admin/profiles/{tenant.users['farmer2']}/roles",
            json={"role": "admin"},
            headers=auth(app, tenant.users[role]),
        )
        assert r.status_code == 403


def test_privilege_fields_in_body_are_rejected(app, client, tenant):
    r = client.post(
        "/api/v1/claims",
        headers=auth(app, tenant.users["farmer"]),
        json={
            "field_id": str(tenant.field_id),
            "event_id": str(tenant.event_id),
            "loss_date": "2026-07-04",
            "status": "approved",
            "role": "admin",
        },
    )
    assert r.status_code == 422
    assert "approved" not in r.get_data(as_text=True)  # validation errors never echo input values


def test_org_header_membership_enforced(app, client, tenant):
    other = make_tenant(app)
    h = auth(app, tenant.users["analyst"], other.org_id)
    r = client.get("/api/v1/claims", headers=h)
    assert r.status_code == 403 and r.json["error"]["code"] == "not_a_member"
    bad = auth(app, tenant.users["analyst"])
    bad["X-Org-Id"] = "not-a-uuid"
    assert client.get("/api/v1/claims", headers=bad).status_code == 400


def test_cross_tenant_objects_are_not_found(app, client, tenant):
    other = make_tenant(app)
    h = auth(app, tenant.users["analyst"])
    assert client.get(f"/api/v1/fields/{other.field_id}", headers=h).status_code == 404
    assert client.get(f"/api/v1/farmers/{other.farmer_id}", headers=h).status_code == 404
    assert client.get(f"/api/v1/events/{other.event_id}", headers=h).status_code == 404
    r = client.post(
        "/api/v1/claims",
        headers=h,
        json={"field_id": str(other.field_id), "event_id": str(tenant.event_id), "loss_date": "2026-07-04"},
    )
    assert r.status_code == 404


def test_farmer_cannot_see_or_use_another_farmers_field(app, client, tenant):
    h2 = auth(app, tenant.users["farmer2"])
    assert client.get(f"/api/v1/fields/{tenant.field_id}", headers=h2).status_code == 404
    assert client.get("/api/v1/fields", headers=h2).json["total"] == 0
    r = client.post(
        "/api/v1/fields",
        headers=h2,
        json={"farmer_id": str(tenant.farmer_id), "name": "x", "boundary": SQUARE},
    )
    assert r.status_code == 404  # REQ-F3


def test_role_gates(app, client, tenant):
    farmer = auth(app, tenant.users["farmer"])
    assert (
        client.post(
            "/api/v1/events",
            headers=farmer,
            json={"event_type": "flood", "name": "x", "started_on": "2026-01-01"},
        ).status_code
        == 403
    )
    assert client.get("/api/v1/audit-logs", headers=auth(app, tenant.users["analyst"])).status_code == 403
    assert client.get("/api/v1/jobs", headers=farmer).status_code == 403
    assert (
        client.get("/api/v1/ops/job-health", headers=auth(app, tenant.users["reviewer"])).status_code == 403
    )
    assert client.post("/api/v1/farmers", headers=farmer, json={"external_ref": "Z-1"}).status_code == 403


def test_dev_login_issues_verifiable_token(app, client, tenant):
    r = client.post("/api/v1/dev/login", json={"profile_id": str(tenant.users["reviewer"])})
    assert r.status_code == 200
    me = client.get("/api/v1/me", headers={"Authorization": "Bearer " + r.json["access_token"]})
    assert me.json["memberships"][0]["roles"] == ["reviewer"]


def test_dev_users_hides_disabled_profiles(app, client, tenant):
    from agrishield.extensions import db
    from agrishield.models import Profile

    listed = lambda: {u["profile_id"] for u in client.get("/api/v1/dev/users").json["items"]}  # noqa: E731
    target = tenant.users["farmer2"]
    assert str(target) in listed()
    with app.app_context():
        db.session.get(Profile, target).status = "disabled"
        db.session.commit()
    try:
        assert str(target) not in listed()
    finally:
        with app.app_context():
            db.session.get(Profile, target).status = "active"
            db.session.commit()
