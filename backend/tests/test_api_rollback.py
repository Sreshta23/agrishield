"""Transaction rollback and graceful failure (Prompt 11 acceptance)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from .conftest import auth
from .test_api_jobs_storage_contract import submitted_claim, upload
from .test_unit_uploads_storage import geotiff

pytestmark = pytest.mark.postgres


def count(app, model, **where):
    from agrishield.extensions import db

    with app.app_context():
        q = select(func.count()).select_from(model)
        for k, v in where.items():
            q = q.where(getattr(model, k) == v)
        n = db.session.execute(q).scalar_one()
        db.session.remove()
        return n


def test_db_unique_violation_race_maps_to_409_and_rolls_back(app, client, tenant, monkeypatch):
    """Simulates two concurrent creates: the app pre-check passes, PostgreSQL's unique index rejects."""
    from sqlalchemy import false

    from agrishield.api.routes import core
    from agrishield.models import AuditLog, Farmer

    admin = auth(app, tenant.users["admin"])
    assert client.post("/api/v1/farmers", headers=admin, json={"external_ref": "RACE-1"}).status_code == 201
    real_select = core.select
    monkeypatch.setattr(core, "select", lambda *a: real_select(*a).where(false()))  # pre-check sees nothing
    before_farmers, before_audit = count(app, Farmer), count(app, AuditLog)
    r = client.post("/api/v1/farmers", headers=admin, json={"external_ref": "RACE-1"})
    assert r.status_code == 409 and r.json["error"]["code"] == "conflict"
    body = r.get_data(as_text=True)
    assert "uq_" not in body and "INSERT" not in body and "RACE-1" not in body
    assert count(app, Farmer) == before_farmers and count(app, AuditLog) == before_audit
    monkeypatch.setattr(core, "select", real_select)
    assert client.post("/api/v1/farmers", headers=admin, json={"external_ref": "RACE-2"}).status_code == 201


def test_failure_after_flush_rolls_back_whole_request(app, client, tenant, monkeypatch):
    from agrishield.api.routes import core
    from agrishield.models import Farmer

    def audit_down(*a, **k):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(core, "record_audit", audit_down)
    before = count(app, Farmer)
    r = client.post(
        "/api/v1/farmers", headers=auth(app, tenant.users["admin"]), json={"external_ref": "ATOMIC-1"}
    )
    assert r.status_code == 500 and "audit store" not in r.get_data(as_text=True)
    assert count(app, Farmer) == before  # no farmer without its audit record


def test_storage_failure_leaves_no_metadata_row(app, client, tenant, monkeypatch):
    from agrishield.models import Artifact
    from agrishield.storage import StorageError, current_store

    claim = submitted_claim(app, client, tenant)
    with app.app_context():
        store = current_store()

    def boom(*a, **k):
        raise StorageError("simulated outage", transient=True)

    monkeypatch.setattr(store, "put", boom)
    before = count(app, Artifact)
    r = upload(client, auth(app, tenant.users["analyst"]), claim["id"], geotiff(), "s.tif", "image/tiff")
    assert r.status_code == 503 and "simulated" not in r.get_data(as_text=True)
    assert count(app, Artifact) == before


def test_unexpected_error_is_500_without_internals(app, client, tenant, monkeypatch):
    from agrishield.api.routes import claims as claim_routes

    def explode(*a, **k):
        raise RuntimeError("secret internal detail /etc/passwd")

    monkeypatch.setattr(claim_routes, "transition", explode)
    farmer = auth(app, tenant.users["farmer"])
    c = client.post(
        "/api/v1/claims",
        headers=farmer,
        json={"field_id": str(tenant.field_id), "event_id": str(tenant.event_id), "loss_date": "2026-07-04"},
    ).json
    r = client.post(
        f"/api/v1/claims/{c['id']}/transitions",
        headers=farmer,
        json={"action": "submit", "expected_version": c["version"]},
    )
    assert r.status_code == 500 and r.json["error"]["code"] == "internal_error"
    assert "secret" not in r.get_data(as_text=True) and "Traceback" not in r.get_data(as_text=True)
    assert client.get(f"/api/v1/claims/{c['id']}", headers=farmer).json["status"] == "draft"
