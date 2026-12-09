"""Artifacts (upload/download), reports, audit log, operations metrics and OpenAPI."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from flask import Blueprint, Response, current_app, jsonify, request
from sqlalchemy import func, select

from ...auth.policy import get_in_org, require_role, require_staff_claim_access, resolve_org
from ...auth.principal import current_principal
from ...errors import ApiError, Conflict, NotFound, ServiceUnavailable
from ...extensions import db
from ...models import Artifact, AuditLog, ProcessingJob, Report
from ...services.artifacts import claim_prefix, signed_url_for, store_artifact
from ...services.audit import record_audit
from ...services.reports import generate_report, verify_report
from ...services.uploads import UploadRejected, validate_upload
from ...storage import LocalObjectStore, SignedUrlInvalid, StorageError, current_store
from .. import schemas as s
from ..contract import endpoint
from ..serializers import paginate

bp = Blueprint("evidence_v1", __name__, url_prefix="/api/v1")


# ---- artifacts -----------------------------------------------------------------------------------
@endpoint(
    bp,
    "/claims/<uuid:claim_id>/artifacts",
    "GET",
    summary="List evidence artifacts for a claim",
    tag="artifacts",
    response=s.ArtifactList,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def list_artifacts(claim_id: uuid.UUID):
    p = current_principal()
    org_id = resolve_org(p)
    claim = require_staff_claim_access(p, org_id, claim_id, action="artifact.list")
    rows = db.session.execute(
        select(Artifact)
        .where(Artifact.claim_id == claim.id, Artifact.retention_state != "deleted")
        .order_by(Artifact.created_at)
    ).scalars()
    return s.ArtifactList(items=[s.ArtifactOut.model_validate(a) for a in rows])


@endpoint(
    bp,
    "/claims/<uuid:claim_id>/artifacts",
    "POST",
    summary="Upload an evidence file (multipart 'file')",
    tag="artifacts",
    response=s.ArtifactOut,
    status=201,
    roles=("analyst", "reviewer"),
    multipart=True,
    limit="20/minute",
    description="Accepts GeoTIFF (with CRS), PNG, JPEG, PDF (no active content), GeoJSON, or a zipped "
    "shapefile. Validated by size, extension, magic bytes, declared type, raster CRS/dimensions "
    "and archive safety before storage.",
    errors=(401, 403, 404, 409, 413, 422, 429),
)
def upload_artifact(claim_id: uuid.UUID):
    p = current_principal()
    org_id = resolve_org(p)
    claim = require_staff_claim_access(p, org_id, claim_id, "analyst", "reviewer", action="artifact.upload")
    if claim.status in {"approved", "rejected", "withdrawn"}:
        raise Conflict("Claim is closed.", code="claim_closed")
    upload = request.files.get("file")
    if upload is None:
        raise ApiError("Send the file as multipart form field 'file'.", code="file_required", status=422)
    settings = current_app.config["SETTINGS"]
    data = upload.stream.read(settings.upload_max_bytes + 1)
    try:
        v = validate_upload(data, upload.filename or "", upload.mimetype, settings.upload_max_bytes)
    except UploadRejected as exc:
        raise ApiError(str(exc), code="upload_rejected", status=422) from exc
    key = f"{claim_prefix(org_id, claim.id)}/uploads/{uuid.uuid4().hex}{v.extension}"
    try:
        art = store_artifact(
            org_id=org_id,
            kind="evidence_upload",
            key=key,
            data=data,
            media_type=v.media_type,
            claim_id=claim.id,
            field_id=claim.field_id,
            original_filename=v.safe_filename,
            provenance={"uploaded_by": str(p.profile_id), "validation": v.details},
            created_by=p.profile_id,
        )
    except StorageError as exc:
        raise ServiceUnavailable("Object storage is temporarily unavailable.") from exc
    record_audit(
        "artifact.uploaded",
        "artifact",
        art.id,
        org_id=org_id,
        metadata={"kind": v.kind, "size_bytes": len(data), "media_type": v.media_type},
    )
    db.session.commit()
    return s.ArtifactOut.model_validate(art)


@endpoint(
    bp,
    "/artifacts/<uuid:artifact_id>/download-url",
    "POST",
    summary="Issue a short-lived download link",
    tag="artifacts",
    response=s.SignedUrlOut,
    roles=("analyst", "reviewer"),
    limit="60/minute",
    errors=(401, 403, 404, 409),
)
def artifact_download_url(artifact_id: uuid.UUID):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", "reviewer", action="artifact.download")
    # Loaded directly (not via get_in_org) so a retention-deleted artifact in the caller's org reports 409.
    art = db.session.get(Artifact, artifact_id)
    if art is None or art.org_id != org_id or art.kind == "model_checkpoint":
        raise NotFound()
    if art.retention_state == "deleted":
        raise Conflict("The artifact has been deleted under the retention policy.", code="artifact_deleted")
    try:
        url, expires = signed_url_for(art, org_id=org_id, purpose="artifact")
    except StorageError as exc:
        raise ServiceUnavailable("Object storage is temporarily unavailable.") from exc
    db.session.commit()
    return s.SignedUrlOut(url=url, expires_at=expires)


@bp.get("/storage/local/<string:token>")
def local_storage_download(token: str):
    """Serve a local-backend object for a valid, unexpired signed token (development/test only)."""
    store = current_store()
    if not isinstance(store, LocalObjectStore):
        raise NotFound()
    try:
        payload = store.verify(token)
        data = store.get(payload["k"])
    except (SignedUrlInvalid, StorageError) as exc:
        raise ApiError(
            "The download link is invalid or has expired.", code="link_invalid", status=403
        ) from exc
    resp = Response(data, mimetype=payload["t"])
    resp.headers["Content-Disposition"] = f'attachment; filename="{payload["f"]}"'
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


# ---- reports -------------------------------------------------------------------------------------
@endpoint(
    bp,
    "/claims/<uuid:claim_id>/reports",
    "POST",
    summary="Generate a versioned evidence report (PDF)",
    tag="reports",
    response=s.ReportOut,
    status=201,
    roles=("analyst", "reviewer"),
    limit="10/minute",
    errors=(401, 403, 404, 429),
)
def create_report(claim_id: uuid.UUID):
    p = current_principal()
    org_id = resolve_org(p)
    claim = require_staff_claim_access(p, org_id, claim_id, "analyst", "reviewer", action="report.generate")
    try:
        report = generate_report(p, org_id, claim)
    except StorageError as exc:
        raise ServiceUnavailable("Object storage is temporarily unavailable.") from exc
    db.session.commit()
    return s.ReportOut.model_validate(report)


@endpoint(
    bp,
    "/claims/<uuid:claim_id>/reports",
    "GET",
    summary="List reports for a claim",
    tag="reports",
    response=s.ReportList,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def list_reports(claim_id: uuid.UUID):
    p = current_principal()
    org_id = resolve_org(p)
    claim = require_staff_claim_access(p, org_id, claim_id, action="report.list")
    rows = db.session.execute(
        select(Report).where(Report.claim_id == claim.id).order_by(Report.report_version.desc())
    ).scalars()
    return s.ReportList(items=[s.ReportOut.model_validate(r) for r in rows])


def _load_report(report_id: uuid.UUID) -> tuple[Report, uuid.UUID]:
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", "reviewer", "admin", action="report.read")
    return get_in_org(Report, report_id, org_id), org_id


@endpoint(
    bp,
    "/reports/<uuid:report_id>/download-url",
    "POST",
    summary="Issue a short-lived report download link",
    tag="reports",
    response=s.SignedUrlOut,
    roles=("analyst", "reviewer", "admin"),
    limit="60/minute",
    errors=(401, 403, 404),
)
def report_download_url(report_id: uuid.UUID):
    report, org_id = _load_report(report_id)
    art = db.session.get(Artifact, report.pdf_artifact_id)
    try:
        url, expires = signed_url_for(art, org_id=org_id, purpose="report")
    except StorageError as exc:
        raise ServiceUnavailable("Object storage is temporarily unavailable.") from exc
    db.session.commit()
    return s.SignedUrlOut(url=url, expires_at=expires)


@endpoint(
    bp,
    "/reports/<uuid:report_id>/verify",
    "GET",
    summary="Verify report integrity (checksums) and whether its sources are still current",
    tag="reports",
    response=s.ReportVerifyOut,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def verify_report_route(report_id: uuid.UUID):
    report, org_id = _load_report(report_id)
    result = verify_report(report)
    record_audit(
        "report.verified",
        "report",
        report.id,
        org_id=org_id,
        metadata={"verified": result["pdf_matches"] and result["manifest_matches"]},
    )
    db.session.commit()
    return s.ReportVerifyOut(**result)


# ---- audit & ops ---------------------------------------------------------------------------------
@endpoint(
    bp,
    "/audit-logs",
    "GET",
    summary="Query the organization audit trail",
    tag="audit",
    query=s.AuditQuery,
    response=s.Page[s.AuditOut],
    roles=("admin",),
    errors=(401, 403),
)
def audit_logs(query: s.AuditQuery):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="audit.read")
    stmt = (
        select(AuditLog)
        .where(AuditLog.org_id == org_id)
        .order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())
    )
    filters = {
        AuditLog.action: query.action,
        AuditLog.target_type: query.target_type,
        AuditLog.target_id: query.target_id,
        AuditLog.actor_id: query.actor_id,
    }
    for col, value in filters.items():
        if value is not None:
            stmt = stmt.where(col == value)
    if query.since:
        stmt = stmt.where(AuditLog.occurred_at >= query.since)
    if query.until:
        stmt = stmt.where(AuditLog.occurred_at < query.until)
    rows, total = paginate(stmt, query)
    items = [
        s.AuditOut(
            id=a.id,
            actor_id=a.actor_id,
            actor_type=a.actor_type,
            action=a.action,
            target_type=a.target_type,
            target_id=a.target_id,
            outcome=a.outcome,
            correlation_id=a.correlation_id,
            metadata=a.metadata_,
            occurred_at=a.occurred_at,
        )
        for (a,) in rows
    ]
    record_audit("audit.queried", "audit_log", None, org_id=org_id, metadata={"count": len(items)})
    db.session.commit()
    return s.Page[s.AuditOut](items=items, page=query.page, page_size=query.page_size, total=total)


@endpoint(
    bp,
    "/ops/job-health",
    "GET",
    summary="Job queue health (no farmer data)",
    tag="ops",
    response=s.JobHealthOut,
    roles=("admin",),
    errors=(401, 403),
)
def job_health():
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="ops.job_health")
    now = datetime.now(UTC)
    day_ago = now - timedelta(hours=24)
    scoped = ProcessingJob.org_id == org_id
    counts = dict(
        db.session.execute(
            select(ProcessingJob.status, func.count()).where(scoped).group_by(ProcessingJob.status)
        ).all()
    )
    oldest = db.session.scalar(
        select(func.min(ProcessingJob.created_at)).where(scoped, ProcessingJob.status == "queued")
    )
    retrying = (
        db.session.scalar(
            select(func.count())
            .select_from(ProcessingJob)
            .where(scoped, ProcessingJob.status == "queued", ProcessingJob.attempts > 0)
        )
        or 0
    )
    stale = (
        db.session.scalar(
            select(func.count())
            .select_from(ProcessingJob)
            .where(scoped, ProcessingJob.status == "running", ProcessingJob.lease_expires_at < now)
        )
        or 0
    )
    finished = dict(
        db.session.execute(
            select(ProcessingJob.status, func.count())
            .where(scoped, ProcessingJob.finished_at >= day_ago)
            .group_by(ProcessingJob.status)
        ).all()
    )
    failures = dict(
        db.session.execute(
            select(ProcessingJob.error_code, func.count())
            .where(scoped, ProcessingJob.status == "failed", ProcessingJob.finished_at >= day_ago)
            .group_by(ProcessingJob.error_code)
        ).all()
    )
    return s.JobHealthOut(
        counts_by_status={k: int(v) for k, v in counts.items()},
        oldest_queued_age_seconds=(now - oldest).total_seconds() if oldest else None,
        retrying=int(retrying),
        stale_leases=int(stale),
        succeeded_last_24h=int(finished.get("succeeded", 0)),
        failed_last_24h=int(finished.get("failed", 0)),
        failures_by_code_24h={str(k): int(v) for k, v in failures.items()},
    )


@bp.get("/openapi.json")
def openapi_json():
    from ..openapi import build_openapi

    return jsonify(build_openapi())
