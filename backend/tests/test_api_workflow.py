"""End-to-end claim workflow over the API with the real worker (REQ-C*, REQ-P*, REQ-R*, REQ-E*)."""

from __future__ import annotations

import json
import uuid

import pytest

from .conftest import SQUARE, auth, drain_jobs

pytestmark = pytest.mark.postgres

JOB = {
    "pre_window": {"start": "2026-06-01", "end": "2026-06-30"},
    "post_window": {"start": "2026-07-08", "end": "2026-08-05"},
    "max_cloud_pct": 40,
}


def create_claim(client, h, t):
    r = client.post(
        "/api/v1/claims",
        headers=h,
        json={
            "field_id": str(t.field_id),
            "event_id": str(t.event_id),
            "loss_date": "2026-07-04",
            "description": "Flooded <b>crop</b>",
        },
    )
    assert r.status_code == 201, r.json
    return r.json


def act(client, h, claim, action, reason=None, key=None, expect=200):
    headers = dict(h)
    if key:
        headers["Idempotency-Key"] = key
    body = {"action": action, "expected_version": claim["version"]}
    if reason:
        body["reason"] = reason
    r = client.post(f"/api/v1/claims/{claim['id']}/transitions", headers=headers, json=body)
    assert r.status_code == expect, r.json
    return r.json


def request_job(client, h, claim_id, key, body=None):
    hh = {**h, "Idempotency-Key": key}
    return client.post(f"/api/v1/claims/{claim_id}/assessment-jobs", headers=hh, json=body or JOB)


def test_full_workflow(app, client, tenant):
    farmer = auth(app, tenant.users["farmer"])
    analyst = auth(app, tenant.users["analyst"])
    reviewer = auth(app, tenant.users["reviewer"])
    admin = auth(app, tenant.users["admin"])

    # farmer registers an additional field and files a claim
    r = client.post(
        "/api/v1/fields",
        headers=farmer,
        json={"farmer_id": str(tenant.farmer_id), "name": "South", "boundary": SQUARE},
    )
    assert r.status_code == 201 and r.json["area_m2"] > 0 and r.json["area_method"].startswith("geodesic")
    claim = create_claim(client, farmer, tenant)
    assert claim["status"] == "draft" and "submit" in claim["allowed_actions"]

    # jobs not allowed before submission
    assert request_job(client, analyst, claim["id"], "job-key-early").status_code == 409
    claim = act(client, farmer, claim, "submit")
    assert claim["status"] == "submitted" and claim["version"] == 2

    # farmer cannot request jobs or read evidence
    assert request_job(client, farmer, claim["id"], "job-key-farmer").status_code == 403
    # analyst requests an assessment; idempotent replay returns the same job, conflicting body => 409
    r1 = request_job(client, analyst, claim["id"], "job-key-0001")
    assert r1.status_code == 202 and r1.json["status"] == "queued"
    r2 = request_job(client, analyst, claim["id"], "job-key-0001")
    assert r2.status_code == 200 and r2.json["id"] == r1.json["id"]
    r3 = request_job(client, analyst, claim["id"], "job-key-0001", {**JOB, "max_cloud_pct": 10})
    assert r3.status_code == 409 and r3.json["error"]["code"] == "idempotency_key_reused"
    assert (
        request_job(client, analyst, claim["id"], "job-key-0002").json["error"]["code"] == "job_in_progress"
    )
    assert (
        client.post(f"/api/v1/claims/{claim['id']}/assessment-jobs", headers=analyst, json=JOB).status_code
        == 400
    )  # Idempotency-Key required

    # reviewer cannot decide while evidence is pending
    claim = act(client, reviewer, claim, "start_review")
    act(client, reviewer, claim, "approve", reason="x", expect=409)

    assert drain_jobs(app) == 1
    job = client.get(f"/api/v1/jobs/{r1.json['id']}", headers=analyst).json
    assert job["status"] == "succeeded" and job["attempts"] == 1

    # claim status is unchanged by the job: model output never decides (REQ-C6)
    claim = client.get(f"/api/v1/claims/{claim['id']}", headers=reviewer).json
    assert claim["status"] == "under_review"

    assessments = client.get(f"/api/v1/claims/{claim['id']}/assessments", headers=analyst).json["items"]
    assert len(assessments) == 1
    a = assessments[0]
    assert a["synthetic_data"] is True and a["review_status"] == "pending_review"
    assert a["affected_area_low_m2"] <= a["affected_area_m2"] <= a["affected_area_high_m2"]
    assert a["pre_acquisition"]["source_id"].startswith("FIXTURE_S2_")
    assert a["model_name"] == "spectral-change-baseline" and a["decision_support_notice"]
    assert {layer["name"] for layer in a["layers"]} == {"pre_ndvi.png", "post_ndvi.png", "damage_mask.png"}
    assert client.get(f"/api/v1/claims/{claim['id']}/assessments", headers=farmer).status_code == 403
    assert client.get(f"/api/v1/assessments/{a['id']}", headers=farmer).status_code == 403

    # approval blocked until the latest assessment is human-reviewed
    r = client.post(
        f"/api/v1/claims/{claim['id']}/transitions",
        headers=reviewer,
        json={"action": "approve", "expected_version": claim["version"], "reason": "ok"},
    )
    assert r.status_code == 409 and r.json["error"]["code"] == "assessment_unreviewed"

    # analyst cannot review; reviewer corrects (append-only history)
    assert (
        client.post(
            f"/api/v1/assessments/{a['id']}/reviews", headers=analyst, json={"action": "accept", "notes": "x"}
        ).status_code
        == 403
    )
    review = client.post(
        f"/api/v1/assessments/{a['id']}/reviews",
        headers=reviewer,
        json={
            "action": "correct",
            "notes": "Edge pixels are a road.",
            "corrected_severity": "moderate",
            "corrected_affected_area_m2": a["affected_area_m2"] * 0.9,
        },
    )
    assert review.status_code == 201 and review.json["review_version"] == 1
    assert (
        client.post(
            f"/api/v1/assessments/{a['id']}/reviews",
            headers=reviewer,
            json={"action": "correct", "notes": "x"},
        ).status_code
        == 422
    )

    # an open discrepancy blocks approval
    d = client.post(
        f"/api/v1/claims/{claim['id']}/discrepancies",
        headers=analyst,
        json={
            "category": "date_mismatch",
            "severity": "medium",
            "description": "Loss date precedes event start.",
        },
    ).json
    r = client.post(
        f"/api/v1/claims/{claim['id']}/transitions",
        headers=reviewer,
        json={"action": "approve", "expected_version": claim["version"], "reason": "ok"},
    )
    assert r.json["error"]["code"] == "open_discrepancies"
    assert (
        client.post(
            f"/api/v1/discrepancies/{d['id']}/resolve",
            headers=analyst,
            json={"status": "resolved", "resolution_note": "x"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/discrepancies/{d['id']}/resolve",
            headers=reviewer,
            json={"status": "dismissed", "resolution_note": "Event start was revised."},
        ).status_code
        == 200
    )

    # farmer and analyst cannot decide; reason required; reviewer approves (human decision)
    act(client, farmer, claim, "approve", reason="x", expect=403)
    act(client, analyst, claim, "approve", reason="x", expect=403)
    act(client, reviewer, claim, "approve", expect=422)
    act(client, reviewer, {**claim, "version": 1}, "approve", reason="x", expect=409)
    decided = act(
        client, reviewer, claim, "approve", reason="Evidence consistent after correction.", key="dec-0001"
    )
    assert decided["status"] == "approved" and decided["decided_by"] == str(tenant.users["reviewer"])
    replay = client.post(
        f"/api/v1/claims/{claim['id']}/transitions",
        headers={**reviewer, "Idempotency-Key": "dec-0001"},
        json={"action": "approve", "expected_version": claim["version"], "reason": "again"},
    )
    assert replay.status_code == 200 and replay.headers.get("Idempotent-Replay") == "true"
    act(client, reviewer, decided, "reject", reason="x", expect=409)  # terminal

    # report: generated, matches stored versions, verifiable, tamper-evident
    rep = client.post(f"/api/v1/claims/{claim['id']}/reports", headers=reviewer)
    assert rep.status_code == 201
    rep = rep.json
    assert rep["assessment_id"] == a["id"] and rep["assessment_version"] == 1
    assert rep["review_id"] == review.json["id"] and rep["claim_version"] == decided["version"]
    v = client.get(f"/api/v1/reports/{rep['id']}/verify", headers=admin).json
    assert v["pdf_matches"] and v["manifest_matches"] and v["source_versions_current"]
    link = client.post(f"/api/v1/reports/{rep['id']}/download-url", headers=reviewer).json
    pdf = client.get(link["url"].replace("http://testserver", ""))
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    assert b"<b>crop</b>" not in pdf.data  # untrusted text escaped (not interpreted as markup)

    with app.app_context():
        from agrishield.extensions import db
        from agrishield.models import Artifact, Report
        from agrishield.storage import current_store

        report = db.session.get(Report, uuid.UUID(rep["id"]))
        art = db.session.get(Artifact, report.pdf_artifact_id)
        current_store().put(art.object_key, b"%PDF-tampered%%EOF", "application/pdf")
        db.session.remove()
    v = client.get(f"/api/v1/reports/{rep['id']}/verify", headers=admin).json
    assert v["pdf_matches"] is False and v["manifest_matches"] is True

    # history & audit trail
    hist = client.get(f"/api/v1/claims/{claim['id']}/history", headers=farmer).json["items"]
    assert [h["to_status"] for h in hist] == ["draft", "submitted", "under_review", "approved"]
    logs = client.get(f"/api/v1/audit-logs?target_id={claim['id']}", headers=admin).json
    actions = {x["action"] for x in logs["items"]}
    assert {"claim.created", "claim.submit", "claim.start_review", "claim.approve"} <= actions
    assert all(x["correlation_id"] for x in logs["items"])
    jh = client.get("/api/v1/ops/job-health", headers=admin).json
    assert jh["succeeded_last_24h"] >= 1


def test_reviewer_cannot_decide_own_claim(app, client, tenant):
    with app.app_context():
        from agrishield.extensions import db
        from agrishield.models import Farmer

        db.session.get(Farmer, tenant.farmer_id).profile_id = tenant.users["reviewer"]
        db.session.commit()
        db.session.remove()
    analyst, reviewer = auth(app, tenant.users["analyst"]), auth(app, tenant.users["reviewer"])
    claim = create_claim(client, analyst, tenant)
    claim = act(client, analyst, claim, "submit")
    r = act(client, reviewer, claim, "start_review", expect=403)
    assert "own claims" in r["error"]["message"]


def test_return_and_resubmit_and_withdraw(app, client, tenant):
    farmer, reviewer = auth(app, tenant.users["farmer"]), auth(app, tenant.users["reviewer"])
    claim = act(client, farmer, create_claim(client, farmer, tenant), "submit")
    claim = act(client, reviewer, claim, "start_review")
    act(client, reviewer, claim, "return", expect=422)  # reason required
    claim = act(client, reviewer, claim, "return", reason="Upload field photos.")
    r = client.patch(
        f"/api/v1/claims/{claim['id']}",
        headers=farmer,
        json={"expected_version": claim["version"], "description": "Updated details"},
    )
    assert r.status_code == 200
    claim = act(client, farmer, r.json, "submit")
    act(client, auth(app, tenant.users["farmer2"]), claim, "withdraw", expect=404)  # other farmer: hidden
    claim = act(client, farmer, claim, "withdraw")
    assert claim["status"] == "withdrawn" and claim["allowed_actions"] == []


def test_field_boundary_locked_after_submission(app, client, tenant):
    farmer = auth(app, tenant.users["farmer"])
    act(client, farmer, create_claim(client, farmer, tenant), "submit")
    r = client.patch(f"/api/v1/fields/{tenant.field_id}", headers=farmer, json={"boundary": SQUARE})
    assert r.status_code == 409 and r.json["error"]["code"] == "field_locked"
    assert (
        client.patch(
            f"/api/v1/fields/{tenant.field_id}", headers=farmer, json={"name": "Renamed"}
        ).status_code
        == 200
    )


def test_invalid_geometry_returns_422_with_reason(app, client, tenant):
    farmer = auth(app, tenant.users["farmer"])
    bad = {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}
    r = client.post(
        "/api/v1/fields",
        headers=farmer,
        json={"farmer_id": str(tenant.farmer_id), "name": "x", "boundary": bad},
    )
    assert r.status_code == 422 and r.json["error"]["code"] == "invalid_geometry"
    v = client.post("/api/v1/fields/validate", headers=farmer, json={"boundary": SQUARE}).json
    assert v["valid"] and v["area_ha"] > 0


def test_import_boundary_from_gis_file(app, client, tenant):
    import io
    import json

    fc = {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "properties": {"survey": "7"}, "geometry": SQUARE}],
    }
    data = json.dumps(fc).encode()

    def post(headers, payload=data, name="farm.geojson"):
        return client.post(
            "/api/v1/fields/import-boundary",
            headers=headers,
            data={"file": (io.BytesIO(payload), name, "application/geo+json")},
            content_type="multipart/form-data",
        )

    assert post({}).status_code == 401
    assert post(auth(app, tenant.users["reviewer"])).status_code == 403  # reviewers do not register fields
    r = post(auth(app, tenant.users["farmer"]))
    assert r.status_code == 200, r.json
    cand = r.json["candidates"][0]
    assert cand["valid"] and cand["properties"] == {"survey": "7"} and cand["area_ha"] > 0
    assert r.json["reader"].startswith("GeoPandas")
    bad = post(auth(app, tenant.users["analyst"]), b"MZ\x90\x00", "farm.exe")
    assert bad.status_code == 422 and bad.json["error"]["code"] == "boundary_import_rejected"
    missing = client.post(
        "/api/v1/fields/import-boundary", headers=auth(app, tenant.users["analyst"]), data={}
    )
    assert missing.status_code == 422 and missing.json["error"]["code"] == "file_required"


def test_claimed_figures_are_verified_against_assessment(app, client, tenant):
    farmer = auth(app, tenant.users["farmer"])
    analyst = auth(app, tenant.users["analyst"])
    base = {"field_id": str(tenant.field_id), "event_id": str(tenant.event_id), "loss_date": "2026-07-04"}
    for bad in ({"claimed_affected_area_ha": -1}, {"claimed_severity": "catastrophic"}):
        assert client.post("/api/v1/claims", headers=farmer, json={**base, **bad}).status_code == 422
    r = client.post(
        "/api/v1/claims",
        headers=farmer,
        json={**base, "claimed_affected_area_ha": 50, "claimed_severity": "moderate"},
    )
    assert r.status_code == 201 and r.json["claimed_affected_area_ha"] == 50.0
    claim = client.patch(
        f"/api/v1/claims/{r.json['id']}",
        headers=farmer,
        json={"expected_version": 1, "claimed_affected_area_ha": 60.5, "claimed_severity": "severe"},
    ).json
    assert claim["claimed_affected_area_ha"] == 60.5 and claim["claimed_severity"] == "severe"
    claim = act(client, farmer, claim, "submit")
    assert request_job(client, analyst, claim["id"], "job-key-verify").status_code == 202
    assert drain_jobs(app) == 1
    a = client.get(f"/api/v1/claims/{claim['id']}/assessments", headers=analyst).json["items"][0]
    v = a["metrics"]["claim_verification"]
    assert v["claimed"] == {"affected_area_ha": 60.5, "severity": "severe", "loss_date": "2026-07-04"}
    codes = {f["code"] for f in v["findings"]}
    # the test field is ~29 ha, so a 60.5 ha claim exceeds the whole field
    assert "claimed_area_exceeds_field" in codes and "synthetic_imagery" in codes
    assert v["verdict"] == "inconclusive"  # synthetic imagery can never verify a claim
    assert a["metrics"]["damage_zones"]["method"].startswith("OpenCV")
    assert a["damage_zones_artifact_id"]  # the map can load the zone outlines
    claim = client.get(f"/api/v1/claims/{claim['id']}", headers=farmer).json
    assert claim["status"] == "submitted"  # verification never changes the claim
    # the evidence report carries the verification and the RF/zone findings into the PDF
    reviewer = auth(app, tenant.users["reviewer"])
    rep = client.post(f"/api/v1/claims/{claim['id']}/reports", headers=reviewer)
    assert rep.status_code == 201, rep.json
    with app.app_context():
        from agrishield.extensions import db
        from agrishield.models import Artifact, Report
        from agrishield.storage import current_store

        report = db.session.get(Report, uuid.UUID(rep.json["id"]))
        art = db.session.get(Artifact, report.manifest_artifact_id)
        manifest = json.loads(current_store().get(art.object_key))
        db.session.remove()
    assert manifest["template_version"] == "evidence-report/1.2.0"
    assert manifest["claim"]["claimed_severity"] == "severe"
    assert manifest["model_findings"]["claim_verification"]["verdict"] == "inconclusive"
    link = client.post(f"/api/v1/reports/{rep.json['id']}/download-url", headers=reviewer).json
    pdf = client.get(link["url"].replace("http://testserver", ""))
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
