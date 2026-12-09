"""Self sign-up access requests: a pending person asks for a role; only an admin of that organisation decides."""

from __future__ import annotations

import dataclasses
import uuid

import pytest

from .conftest import auth, make_tenant

ME = "/api/v1/me/access-request"
ADMIN = "/api/v1/admin/access-requests"


@pytest.fixture()
def signup(app, tenant):
    """Point sign-ups at the tenant's organisation for the duration of one test."""
    from agrishield.extensions import db
    from agrishield.models import Organization

    with app.app_context():
        slug = db.session.get(Organization, tenant.org_id).slug
        db.session.remove()
    original = app.config["SETTINGS"]
    app.config["SETTINGS"] = dataclasses.replace(original, signup_org_slug=slug)
    yield tenant
    app.config["SETTINGS"] = original


def _newcomer(app):
    pid = uuid.uuid4()
    return pid, auth(app, pid)


def test_farmer_request_approved_grants_role_and_links_farmer(app, client, signup):
    t = signup
    pid, me = _newcomer(app)
    first = client.get(ME, headers=me)
    assert first.status_code == 200 and first.json["signup_open"] and first.json["request"] is None

    r = client.post(ME, headers=me, json={"role": "farmer", "message": "Village Rampur, 3 acres"})
    assert r.status_code == 201, r.json
    assert r.json["status"] == "pending" and r.json["requested_role"] == "farmer"
    rid = r.json["id"]
    assert client.post(ME, headers=me, json={"role": "farmer"}).json["error"]["code"] == "request_pending"

    admin = auth(app, t.users["admin"], t.org_id)
    listed = client.get(ADMIN, headers=admin)
    assert listed.status_code == 200 and rid in {i["id"] for i in listed.json["items"]}
    assert client.get(ADMIN, headers=auth(app, t.users["analyst"], t.org_id)).status_code == 403

    ok = client.post(f"{ADMIN}/{rid}/approve", headers=admin, json={})
    assert ok.status_code == 200 and ok.json["status"] == "approved" and ok.json["decided_at"]
    assert client.post(f"{ADMIN}/{rid}/approve", headers=admin, json={}).status_code == 409

    now = client.get("/api/v1/me", headers=me).json
    assert now["status"] == "active" and now["memberships"][0]["roles"] == ["farmer"]
    farmers = client.get("/api/v1/farmers", headers=admin).json["items"]
    assert any(f["external_ref"].startswith("SELF-") and f["profile_linked"] for f in farmers)
    with app.app_context():
        from agrishield.extensions import db
        from agrishield.models import AuditLog

        actions = {a.action for a in db.session.query(AuditLog).filter(AuditLog.target_id == rid)}
        db.session.remove()
    assert {"access.requested", "admin.access_approved"} <= actions


def test_reject_needs_a_note_and_person_may_ask_again(app, client, signup):
    t = signup
    _pid, me = _newcomer(app)
    rid = client.post(ME, headers=me, json={"role": "analyst"}).json["id"]
    admin = auth(app, t.users["admin"], t.org_id)
    assert client.post(f"{ADMIN}/{rid}/reject", headers=admin, json={}).status_code == 422
    r = client.post(f"{ADMIN}/{rid}/reject", headers=admin, json={"note": "Please use your company email."})
    assert r.status_code == 200 and r.json["status"] == "rejected"

    mine = client.get(ME, headers=me).json["request"]
    assert mine["status"] == "rejected" and mine["decision_note"] == "Please use your company email."
    assert client.get("/api/v1/me", headers=me).json["status"] == "pending"
    assert client.post(ME, headers=me, json={"role": "reviewer"}).status_code == 201


def test_admin_role_cannot_be_requested_and_members_cannot_request(app, client, signup):
    t = signup
    _pid, me = _newcomer(app)
    assert client.post(ME, headers=me, json={"role": "admin"}).status_code == 422
    assert client.post(ME, headers=me, json={"role": "farmer", "extra": 1}).status_code == 422
    member = auth(app, t.users["analyst"], t.org_id)
    assert (
        client.post(ME, headers=member, json={"role": "reviewer"}).json["error"]["code"] == "already_member"
    )


def test_only_admins_of_the_same_org_can_decide(app, client, signup):
    t = signup
    other = make_tenant(app, roles=("admin",))
    _pid, me = _newcomer(app)
    rid = client.post(ME, headers=me, json={"role": "reviewer"}).json["id"]
    foreign_admin = auth(app, other.users["admin"], other.org_id)
    assert client.post(f"{ADMIN}/{rid}/approve", headers=foreign_admin, json={}).status_code == 404
    assert rid not in {i["id"] for i in client.get(ADMIN, headers=foreign_admin).json["items"]}
    for role in ("analyst", "reviewer", "farmer"):
        h = auth(app, t.users[role], t.org_id)
        assert client.post(f"{ADMIN}/{rid}/approve", headers=h, json={}).status_code == 403
    assert client.post(ME, headers=me, json={"role": "farmer"}).status_code == 409  # still pending
    assert client.get(ME).status_code == 401


def test_signup_closed_without_a_target_org(app, client, tenant):
    make_tenant(app, roles=("admin",))  # two or more organisations and no SIGNUP_ORG_SLUG
    _pid, me = _newcomer(app)
    assert client.get(ME, headers=me).json["signup_open"] is False
    assert client.post(ME, headers=me, json={"role": "farmer"}).json["error"]["code"] == "signup_closed"
