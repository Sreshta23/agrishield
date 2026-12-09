"""Job retries/leases, storage upload/download/retention, API contract, rate limits, failure envelopes."""

from __future__ import annotations

import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from .conftest import auth, base_settings, drain_jobs
from .test_api_workflow import JOB, act, create_claim, request_job
from .test_unit_uploads_storage import geotiff

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]


def submitted_claim(app, client, tenant):
    farmer = auth(app, tenant.users["farmer"])
    return act(client, farmer, create_claim(client, farmer, tenant), "submit")


def job_row(app, job_id):
    from agrishield.extensions import db
    from agrishield.models import ProcessingJob

    with app.app_context():
        job = db.session.get(ProcessingJob, uuid.UUID(job_id))
        db.session.expunge(job)
        db.session.remove()
        return job


def make_runnable(app, job_id):
    from agrishield.extensions import db

    with app.app_context():
        db.session.execute(
            text("UPDATE processing_jobs SET run_after = now() WHERE id = :id"), {"id": job_id}
        )
        db.session.commit()
        db.session.remove()


# ---- jobs ----------------------------------------------------------------------------------------
def test_transient_errors_retry_with_backoff_then_fail(app, client, tenant):
    claim = submitted_claim(app, client, tenant)
    analyst = auth(app, tenant.users["analyst"])
    job = request_job(
        client, analyst, claim["id"], "retry-key-01", {**JOB, "fixture_scenario": "transient_error"}
    ).json
    assert drain_jobs(app) == 1
    j = job_row(app, job["id"])
    assert j.status == "queued" and j.attempts == 1 and j.error_code == "provider_unavailable"
    assert j.run_after > datetime.now(UTC) + timedelta(seconds=20)  # exponential backoff (30 s base)
    for _ in range(2):
        make_runnable(app, job["id"])
        drain_jobs(app)
    j = job_row(app, job["id"])
    assert j.status == "failed" and j.attempts == 3 and j.error_code == "provider_unavailable"
    api = client.get(f"/api/v1/jobs/{job['id']}", headers=analyst).json
    assert api["error_code"] == "provider_unavailable" and "Traceback" not in (api["error_message"] or "")


@pytest.mark.parametrize(
    ("scenario", "code"), [("no_imagery", "no_eligible_imagery"), ("cloudy", "insufficient_valid_coverage")]
)
def test_permanent_failures_not_retried(app, client, tenant, scenario, code):
    claim = submitted_claim(app, client, tenant)
    analyst = auth(app, tenant.users["analyst"])
    job = request_job(
        client, analyst, claim["id"], f"perm-{scenario}", {**JOB, "fixture_scenario": scenario}
    ).json
    drain_jobs(app)
    j = job_row(app, job["id"])
    assert j.status == "failed" and j.attempts == 1 and j.error_code == code
    assert client.get(f"/api/v1/claims/{claim['id']}/assessments", headers=analyst).json["items"] == []


def test_expired_lease_is_reclaimed_and_result_not_duplicated(app, client, tenant):
    from agrishield.extensions import db
    from agrishield.services.jobs import claim_next_job

    claim = submitted_claim(app, client, tenant)
    analyst = auth(app, tenant.users["analyst"])
    job = request_job(client, analyst, claim["id"], "lease-key-01").json
    with app.app_context():
        assert claim_next_job("dead-worker", 600) == uuid.UUID(job["id"])  # worker "dies" holding the lease
        db.session.execute(
            text("UPDATE processing_jobs SET lease_expires_at = now() - interval '1 second' WHERE id = :id"),
            {"id": job["id"]},
        )
        db.session.commit()
        db.session.remove()
    assert drain_jobs(app) == 1
    j = job_row(app, job["id"])
    assert j.status == "succeeded" and j.attempts == 2
    assert len(client.get(f"/api/v1/claims/{claim['id']}/assessments", headers=analyst).json["items"]) == 1


def test_cancel_only_queued(app, client, tenant):
    claim = submitted_claim(app, client, tenant)
    analyst = auth(app, tenant.users["analyst"])
    job = request_job(client, analyst, claim["id"], "cancel-key-1").json
    assert (
        client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=auth(app, tenant.users["farmer"])).status_code
        == 403
    )
    r = client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=analyst)
    assert r.status_code == 200 and r.json["status"] == "cancelled"
    assert client.post(f"/api/v1/jobs/{job['id']}/cancel", headers=analyst).status_code == 409
    assert drain_jobs(app) == 0


def test_worker_never_changes_claim_status(app, client, tenant):
    """REQ-C6: no job/worker code path calls the claim transition service."""
    worker_src = (ROOT / "backend" / "agrishield" / "worker.py").read_text(encoding="utf-8")
    pipeline_src = "".join(
        p.read_text(encoding="utf-8") for p in (ROOT / "backend" / "agrishield" / "pipeline").rglob("*.py")
    )
    for src in (worker_src, pipeline_src):
        assert "services.claims" not in src and "transition(" not in src and '.status = "approved"' not in src


# ---- storage -------------------------------------------------------------------------------------
def upload(client, h, claim_id, data, name, mimetype):
    return client.post(
        f"/api/v1/claims/{claim_id}/artifacts",
        headers=h,
        data={"file": (io.BytesIO(data), name, mimetype)},
        content_type="multipart/form-data",
    )


def test_upload_download_and_authorization(app, client, tenant):
    claim = submitted_claim(app, client, tenant)
    analyst, farmer = auth(app, tenant.users["analyst"]), auth(app, tenant.users["farmer"])
    assert upload(client, farmer, claim["id"], geotiff(), "s.tif", "image/tiff").status_code == 403
    r = upload(client, analyst, claim["id"], geotiff(), "../../scene.tif", "image/tiff")
    assert r.status_code == 201, r.json
    art = r.json
    assert art["original_filename"] == "scene.tif" and len(art["sha256"]) == 64
    bad = upload(client, analyst, claim["id"], b"%PDF-1.4 /JavaScript %%EOF", "x.pdf", "application/pdf")
    assert bad.status_code == 422 and bad.json["error"]["code"] == "upload_rejected"

    assert client.post(f"/api/v1/artifacts/{art['id']}/download-url", headers=farmer).status_code == 403
    link = client.post(f"/api/v1/artifacts/{art['id']}/download-url", headers=analyst).json
    assert datetime.fromisoformat(link["expires_at"]) <= datetime.now(UTC) + timedelta(seconds=301)
    got = client.get(link["url"].replace("http://testserver", ""))
    assert got.status_code == 200 and got.data == geotiff()

    # expired and tampered links fail
    with app.app_context():
        from agrishield.storage import current_store

        store = current_store()
        key = store.verify(link["url"].rsplit("/", 1)[1])["k"]
        expired = store.sign(key, 60, "x.tif", "image/tiff", now=1000)
    assert client.get(f"/api/v1/storage/local/{expired}").status_code == 403
    assert client.get(link["url"].replace("http://testserver", "")[:-3] + "AAA").status_code == 403

    # metadata reconciles with stored bytes
    with app.app_context():
        from agrishield.extensions import db
        from agrishield.models import Artifact
        from agrishield.services.artifacts import verify_artifact

        assert verify_artifact(db.session.get(Artifact, uuid.UUID(art["id"])))
        db.session.remove()

    other = auth(app, tenant.users["analyst"])
    other_tenant_link = client.post(f"/api/v1/artifacts/{uuid.uuid4()}/download-url", headers=other)
    assert other_tenant_link.status_code == 404


def test_retention_sweep_deletes_bytes_keeps_tombstone(app, client, tenant):
    from agrishield.extensions import db
    from agrishield.models import Artifact
    from agrishield.services import retention

    claim = submitted_claim(app, client, tenant)
    analyst = auth(app, tenant.users["analyst"])
    art_id = upload(client, analyst, claim["id"], geotiff(), "s.tif", "image/tiff").json["id"]
    with app.app_context():
        art = db.session.get(Artifact, uuid.UUID(art_id))
        retention.schedule_deletion(art, after_days=0)
        db.session.commit()
        assert retention.sweep(dry_run=True)["due"] >= 1
        stats = retention.sweep(now=datetime.now(UTC) + timedelta(seconds=1))
        assert stats["deleted"] >= 1
        art = db.session.get(Artifact, uuid.UUID(art_id))
        assert art.retention_state == "deleted" and art.deleted_at is not None
        from agrishield.storage import current_store

        assert not current_store().exists(art.object_key)
        with pytest.raises(retention.RetentionError):
            retention.place_hold(art)
        db.session.remove()
    r = client.post(f"/api/v1/artifacts/{art_id}/download-url", headers=analyst)
    assert r.status_code == 409 and r.json["error"]["code"] == "artifact_deleted"


def test_report_evidence_protected_from_casual_deletion(app, client, tenant):
    from agrishield.extensions import db
    from agrishield.models import Artifact, Report
    from agrishield.services import retention

    claim = submitted_claim(app, client, tenant)
    rep = client.post(
        f"/api/v1/claims/{claim['id']}/reports", headers=auth(app, tenant.users["analyst"])
    ).json
    with app.app_context():
        pdf = db.session.get(Artifact, db.session.get(Report, uuid.UUID(rep["id"])).pdf_artifact_id)
        with pytest.raises(retention.RetentionError):
            retention.schedule_deletion(pdf, 0)
        db.session.remove()


# ---- contract ------------------------------------------------------------------------------------
def test_openapi_covers_every_api_route(app, client, pg):
    spec = client.get("/api/v1/openapi.json").json
    documented = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
    import re

    undocumented = []
    for rule in app.url_map.iter_rules():
        if not (rule.rule.startswith("/api/") or rule.rule in {"/healthz", "/readyz"}):
            continue
        if rule.rule in {"/api/v1/openapi.json", "/api/v1/storage/local/<string:token>"}:
            continue
        path = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", rule.rule)
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            if (method, path) not in documented:
                undocumented.append((method, path))
    assert undocumented == []


def test_committed_openapi_matches_implementation(client, pg):
    committed = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
    assert committed == client.get("/api/v1/openapi.json").json, (
        "run: flask openapi export ../docs/openapi.json"
    )


def test_error_envelope_is_safe(app, client, tenant):
    r = client.get(f"/api/v1/claims/{uuid.uuid4()}", headers=auth(app, tenant.users["analyst"]))
    assert r.status_code == 404 and set(r.json["error"]) == {"code", "message", "request_id"}
    assert r.headers["X-Request-ID"] == r.json["error"]["request_id"]
    r = client.get("/api/v1/claims?page_size=1000", headers=auth(app, tenant.users["analyst"]))
    assert r.status_code == 422 and r.json["error"]["details"][0]["loc"] == "page_size"
    r = client.post(
        "/api/v1/claims",
        headers=auth(app, tenant.users["farmer"]),
        data="not json",
        content_type="application/json",
    )
    assert r.status_code == 400 and r.json["error"]["code"] == "invalid_json"
    r = client.get(
        "/api/v1/me", headers={**auth(app, tenant.users["farmer"]), "X-Request-ID": "abc-123-def-456"}
    )
    assert r.headers["X-Request-ID"] == "abc-123-def-456"
    assert r.headers["Cache-Control"] == "no-store" and r.headers["X-Content-Type-Options"] == "nosniff"


def test_cors_allowlist(client, pg):
    ok = client.options(
        "/api/v1/me", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"}
    )
    assert ok.headers.get("Access-Control-Allow-Origin") == "http://localhost:5173"
    bad = client.options(
        "/api/v1/me", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"}
    )
    assert "Access-Control-Allow-Origin" not in bad.headers


def test_rate_limit_returns_429(pg, tmp_path, monkeypatch):
    from agrishield import create_app

    monkeypatch.setenv("RATELIMIT_IN_TESTS", "1")
    app = create_app(base_settings(pg.sqla(pg.api_uri), None, tmp_path))
    client = app.test_client()
    codes = [
        client.post("/api/v1/dev/login", json={"profile_id": str(uuid.uuid4())}).status_code
        for _ in range(22)
    ]
    assert codes[0] == 404 and codes[-1] == 429
    r = client.post("/api/v1/dev/login", json={"profile_id": str(uuid.uuid4())})
    assert r.json["error"]["code"] == "rate_limited"


def test_database_outage_is_503_without_details(tmp_path):
    from agrishield import create_app

    app = create_app(
        base_settings(
            "postgresql+psycopg://agrishield_api:pw@127.0.0.1:1/none?connect_timeout=1",
            None,
            tmp_path,
            DB_CONNECT_TIMEOUT_SECONDS="1",
        )
    )
    client = app.test_client()
    r = client.get("/readyz")
    assert r.status_code == 503 and r.json["checks"]["database"] == "unavailable"
    r = client.get("/api/v1/me", headers=auth(app, uuid.uuid4()))
    assert r.status_code == 503 and "127.0.0.1" not in r.get_data(as_text=True)
    assert "pw" not in r.get_data(as_text=True)


def test_dev_login_hidden_when_disabled(pg, tmp_path):
    from agrishield import create_app

    app = create_app(base_settings(pg.sqla(pg.api_uri), None, tmp_path, AUTH_DEV_LOGIN_ENABLED="false"))
    client = app.test_client()
    assert client.post("/api/v1/dev/login", json={"profile_id": str(uuid.uuid4())}).status_code == 404
    assert client.get("/api/v1/auth/config").json["dev_login_enabled"] is False


def test_worker_stops_gracefully_after_current_job(app, client, tenant):
    import threading

    from agrishield.worker import run_forever

    claim = submitted_claim(app, client, tenant)
    analyst = auth(app, tenant.users["analyst"])
    job = request_job(client, analyst, claim["id"], "graceful-key-1").json
    stop = threading.Event()
    with app.app_context():
        from agrishield import worker

        real = worker.run_once

        def once_then_stop(wid):
            result = real(wid)
            stop.set()  # simulates SIGTERM arriving while a job is processed
            return result

        worker.run_once = once_then_stop
        try:
            run_forever(stop_event=stop)
        finally:
            worker.run_once = real
    assert job_row(app, job["id"]).status == "succeeded"
