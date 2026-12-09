"""Claims, state transitions, processing jobs, assessments, reviews and discrepancies."""

from __future__ import annotations

import uuid

from flask import Blueprint, request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ...auth.policy import (
    claim_owned_by,
    deny,
    get_in_org,
    load_claim,
    load_field,
    owns_farmer,
    require_role,
    require_staff_claim_access,
    resolve_org,
)
from ...auth.principal import current_principal
from ...errors import Conflict
from ...extensions import db
from ...models import (
    AssessmentReview,
    ClaimDiscrepancy,
    ClaimStatusHistory,
    DamageAssessment,
    DisasterEvent,
    Farmer,
    InsuranceClaim,
    ProcessingJob,
)
from ...services import assessments as assess_svc
from ...services import jobs as jobs_svc
from ...services.audit import record_audit
from ...services.claims import EDITABLE_STATUSES, new_claim_number, transition
from .. import schemas as s
from ..contract import endpoint
from ..serializers import assessment_out, claim_out, claim_out_row, claim_select, paginate

bp = Blueprint("claims_v1", __name__, url_prefix="/api/v1")


# ---- claims --------------------------------------------------------------------------------------
@endpoint(
    bp,
    "/claims",
    "GET",
    summary="List claims (staff: organization; farmer: own)",
    tag="claims",
    query=s.ClaimQuery,
    response=s.Page[s.ClaimOut],
    errors=(401, 403),
)
def list_claims(query: s.ClaimQuery):
    p = current_principal()
    org_id = resolve_org(p)
    stmt = claim_select().where(InsuranceClaim.org_id == org_id).order_by(InsuranceClaim.created_at.desc())
    if not p.is_staff(org_id):
        stmt = stmt.where(Farmer.profile_id == p.profile_id, Farmer.deleted_at.is_(None))
    for col, value in (
        (InsuranceClaim.status, query.status),
        (InsuranceClaim.field_id, query.field_id),
        (InsuranceClaim.farmer_id, query.farmer_id),
    ):
        if value is not None:
            stmt = stmt.where(col == value)
    rows, total = paginate(stmt, query)
    return s.Page[s.ClaimOut](
        items=[claim_out_row(r, p) for r in rows], page=query.page, page_size=query.page_size, total=total
    )


@endpoint(
    bp,
    "/claims",
    "POST",
    summary="Create a draft claim",
    tag="claims",
    body=s.ClaimIn,
    response=s.ClaimOut,
    status=201,
    roles=("farmer", "analyst"),
    errors=(401, 403, 404, 422),
)
def create_claim(body: s.ClaimIn):
    p = current_principal()
    org_id = resolve_org(p)
    field = load_field(p, org_id, body.field_id)
    farmer = db.session.get(Farmer, field.farmer_id)
    if not (p.has_role(org_id, "analyst") or owns_farmer(p, farmer)):
        raise deny(p, "claim.create", "field", field.id)
    event = get_in_org(DisasterEvent, body.event_id, org_id)
    if event.status == "closed":
        raise Conflict("Claims cannot be filed against a closed event.", code="event_closed")
    for _attempt in range(3):
        claim = InsuranceClaim(
            org_id=org_id,
            claim_number=new_claim_number(),
            farmer_id=farmer.id,
            field_id=field.id,
            event_id=event.id,
            loss_date=body.loss_date,
            policy_reference=body.policy_reference,
            description=body.description,
            claimed_affected_area_m2=(
                round(body.claimed_affected_area_ha * 10_000, 2)
                if body.claimed_affected_area_ha is not None
                else None
            ),
            claimed_severity=body.claimed_severity,
            created_by=p.profile_id,
        )
        db.session.add(claim)
        try:
            db.session.flush()
            break
        except IntegrityError:  # claim number collision (random suffix); retry
            db.session.rollback()
    else:  # pragma: no cover
        raise Conflict("Could not allocate a claim number; retry.")
    db.session.add(
        ClaimStatusHistory(
            claim_id=claim.id, from_status=None, to_status="draft", action="create", actor_id=p.profile_id
        )
    )
    record_audit("claim.created", "claim", claim.id, org_id=org_id)
    db.session.commit()
    return claim_out(claim, p)


@endpoint(
    bp,
    "/claims/<uuid:claim_id>",
    "GET",
    summary="Get a claim",
    tag="claims",
    response=s.ClaimOut,
    errors=(401, 403, 404),
)
def get_claim(claim_id: uuid.UUID):
    p = current_principal()
    return claim_out(load_claim(p, resolve_org(p), claim_id), p)


@endpoint(
    bp,
    "/claims/<uuid:claim_id>",
    "PATCH",
    summary="Edit a draft or returned claim",
    tag="claims",
    body=s.ClaimPatch,
    response=s.ClaimOut,
    errors=(401, 403, 404, 409, 422),
)
def update_claim(claim_id: uuid.UUID, body: s.ClaimPatch):
    p = current_principal()
    org_id = resolve_org(p)
    claim = load_claim(p, org_id, claim_id, for_update=True)
    if not (claim_owned_by(p, claim) or p.has_role(org_id, "analyst")):
        raise deny(p, "claim.update", "claim", claim.id)
    if claim.status not in EDITABLE_STATUSES:
        raise Conflict(f"A {claim.status} claim cannot be edited.", code="claim_not_editable")
    if claim.version != body.expected_version:
        raise Conflict(
            "The claim was changed by someone else; reload and retry.",
            code="version_conflict",
            details={"current_version": claim.version},
        )
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    if "event_id" in changes:
        get_in_org(DisasterEvent, changes["event_id"], org_id)
    if "claimed_affected_area_ha" in changes:
        ha = changes.pop("claimed_affected_area_ha")
        changes["claimed_affected_area_m2"] = round(ha * 10_000, 2) if ha is not None else None
    for k, v in changes.items():
        setattr(claim, k, v)
    claim.version += 1
    record_audit(
        "claim.updated",
        "claim",
        claim.id,
        org_id=org_id,
        metadata={"fields_changed": sorted(changes), "version": claim.version},
    )
    db.session.commit()
    return claim_out(claim, p)


@endpoint(
    bp,
    "/claims/<uuid:claim_id>/transitions",
    "POST",
    summary="Apply a claim state transition",
    tag="claims",
    body=s.TransitionIn,
    response=s.ClaimOut,
    idempotency="optional",
    description="Actions: submit, withdraw (owner); start_review, return, approve, reject (reviewer). "
    "approve/reject are human decisions. Send Idempotency-Key to make retries safe.",
    errors=(401, 403, 404, 409, 422),
)
def claim_transition(claim_id: uuid.UUID, body: s.TransitionIn):
    p = current_principal()
    org_id = resolve_org(p)
    key = request.headers.get("Idempotency-Key") or None
    claim, replay = transition(p, org_id, claim_id, body.action, body.expected_version, body.reason, key)
    db.session.commit()
    return claim_out(claim, p), 200, {"Idempotent-Replay": "true"} if replay else {}


@endpoint(
    bp,
    "/claims/<uuid:claim_id>/history",
    "GET",
    summary="Claim status history",
    tag="claims",
    response=s.HistoryList,
    errors=(401, 403, 404),
)
def claim_history(claim_id: uuid.UUID):
    p = current_principal()
    claim = load_claim(p, resolve_org(p), claim_id)
    rows = db.session.execute(
        select(ClaimStatusHistory)
        .where(ClaimStatusHistory.claim_id == claim.id)
        .order_by(ClaimStatusHistory.created_at)
    ).scalars()
    return s.HistoryList(items=[s.HistoryOut.model_validate(r) for r in rows])


# ---- jobs ----------------------------------------------------------------------------------------
@endpoint(
    bp,
    "/claims/<uuid:claim_id>/assessment-jobs",
    "POST",
    summary="Request an imagery damage assessment",
    tag="jobs",
    body=s.AssessmentJobIn,
    response=s.JobOut,
    status=202,
    idempotency="required",
    roles=("analyst", "reviewer"),
    limit="10/minute",
    description="Asynchronous. Returns 202 with a job to poll. Replaying the same Idempotency-Key with the "
    "same body returns the existing job (200); with a different body returns 409.",
    errors=(400, 401, 403, 404, 409, 422, 429),
)
def request_assessment(claim_id: uuid.UUID, body: s.AssessmentJobIn):
    p = current_principal()
    org_id = resolve_org(p)
    claim = require_staff_claim_access(p, org_id, claim_id, "analyst", "reviewer", action="job.request")
    job, created = jobs_svc.submit_assessment_job(
        p, claim, body.model_dump(mode="json"), request.headers["Idempotency-Key"]
    )
    db.session.commit()
    return s.JobOut.model_validate(job), 202 if created else 200


@endpoint(
    bp,
    "/jobs",
    "GET",
    summary="List processing jobs",
    tag="jobs",
    query=s.JobQuery,
    response=s.Page[s.JobOut],
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403),
)
def list_jobs(query: s.JobQuery):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", "reviewer", "admin", action="job.list")
    stmt = (
        select(ProcessingJob).where(ProcessingJob.org_id == org_id).order_by(ProcessingJob.created_at.desc())
    )
    if query.claim_id:
        stmt = stmt.where(ProcessingJob.claim_id == query.claim_id)
    if query.status:
        stmt = stmt.where(ProcessingJob.status == query.status)
    rows, total = paginate(stmt, query)
    return s.Page[s.JobOut](
        items=[s.JobOut.model_validate(r[0]) for r in rows],
        page=query.page,
        page_size=query.page_size,
        total=total,
    )


def _load_job(job_id: uuid.UUID) -> tuple[ProcessingJob, uuid.UUID]:
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", "reviewer", "admin", action="job.read")
    return get_in_org(ProcessingJob, job_id, org_id), org_id


@endpoint(
    bp,
    "/jobs/<uuid:job_id>",
    "GET",
    summary="Get job status",
    tag="jobs",
    response=s.JobOut,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def get_job(job_id: uuid.UUID):
    job, _ = _load_job(job_id)
    return s.JobOut.model_validate(job)


@endpoint(
    bp,
    "/jobs/<uuid:job_id>/cancel",
    "POST",
    summary="Cancel a queued job",
    tag="jobs",
    response=s.JobOut,
    roles=("analyst", "reviewer"),
    errors=(401, 403, 404, 409),
)
def cancel_job(job_id: uuid.UUID):
    p = current_principal()
    job, org_id = _load_job(job_id)
    require_role(p, org_id, "analyst", "reviewer", action="job.cancel")
    job = jobs_svc.cancel_job(job)
    db.session.commit()
    return s.JobOut.model_validate(job)


# ---- assessments ---------------------------------------------------------------------------------
@endpoint(
    bp,
    "/claims/<uuid:claim_id>/assessments",
    "GET",
    summary="List damage assessments for a claim",
    tag="assessments",
    response=s.AssessmentList,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def list_assessments(claim_id: uuid.UUID):
    p = current_principal()
    org_id = resolve_org(p)
    claim = require_staff_claim_access(p, org_id, claim_id, action="assessment.list")
    rows = db.session.execute(
        select(DamageAssessment)
        .where(DamageAssessment.claim_id == claim.id)
        .order_by(DamageAssessment.version.desc())
    ).scalars()
    return s.AssessmentList(items=[assessment_out(a) for a in rows])


def _load_assessment(assessment_id: uuid.UUID) -> tuple[DamageAssessment, uuid.UUID]:
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", "reviewer", "admin", action="assessment.read")
    return get_in_org(DamageAssessment, assessment_id, org_id), org_id


@endpoint(
    bp,
    "/assessments/<uuid:assessment_id>",
    "GET",
    summary="Get a damage assessment with provenance",
    tag="assessments",
    response=s.AssessmentOut,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def get_assessment(assessment_id: uuid.UUID):
    a, _ = _load_assessment(assessment_id)
    return assessment_out(a)


@endpoint(
    bp,
    "/assessments/<uuid:assessment_id>/reviews",
    "GET",
    summary="Assessment review history",
    tag="assessments",
    response=s.ReviewList,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def list_reviews(assessment_id: uuid.UUID):
    a, _ = _load_assessment(assessment_id)
    rows = db.session.execute(
        select(AssessmentReview)
        .where(AssessmentReview.assessment_id == a.id)
        .order_by(AssessmentReview.review_version)
    ).scalars()
    return s.ReviewList(items=[s.ReviewOut.model_validate(r) for r in rows])


@endpoint(
    bp,
    "/assessments/<uuid:assessment_id>/reviews",
    "POST",
    summary="Record a human review (accept / correct / reject evidence)",
    tag="assessments",
    body=s.ReviewIn,
    response=s.ReviewOut,
    status=201,
    roles=("reviewer",),
    errors=(401, 403, 404, 409, 422),
)
def create_review(assessment_id: uuid.UUID, body: s.ReviewIn):
    p = current_principal()
    org_id = resolve_org(p)
    review = assess_svc.review_assessment(
        p,
        org_id,
        assessment_id,
        action=body.action,
        notes=body.notes,
        corrected_area=body.corrected_affected_area_m2,
        corrected_severity=body.corrected_severity,
    )
    db.session.commit()
    return s.ReviewOut.model_validate(review)


# ---- discrepancies -------------------------------------------------------------------------------
@endpoint(
    bp,
    "/claims/<uuid:claim_id>/discrepancies",
    "GET",
    summary="List claim discrepancies",
    tag="discrepancies",
    response=s.DiscrepancyList,
    roles=("analyst", "reviewer", "admin"),
    errors=(401, 403, 404),
)
def list_discrepancies(claim_id: uuid.UUID):
    p = current_principal()
    org_id = resolve_org(p)
    claim = require_staff_claim_access(p, org_id, claim_id, action="discrepancy.list")
    rows = db.session.execute(
        select(ClaimDiscrepancy)
        .where(ClaimDiscrepancy.claim_id == claim.id)
        .order_by(ClaimDiscrepancy.created_at)
    ).scalars()
    return s.DiscrepancyList(items=[s.DiscrepancyOut.model_validate(r) for r in rows])


@endpoint(
    bp,
    "/claims/<uuid:claim_id>/discrepancies",
    "POST",
    summary="Flag a discrepancy",
    tag="discrepancies",
    body=s.DiscrepancyIn,
    response=s.DiscrepancyOut,
    status=201,
    roles=("analyst", "reviewer"),
    errors=(401, 403, 404, 409, 422),
)
def create_discrepancy(claim_id: uuid.UUID, body: s.DiscrepancyIn):
    p = current_principal()
    org_id = resolve_org(p)
    disc = assess_svc.create_discrepancy(
        p,
        org_id,
        claim_id,
        category=body.category,
        severity=body.severity,
        description=body.description,
        assessment_id=body.assessment_id,
    )
    db.session.commit()
    return s.DiscrepancyOut.model_validate(disc)


@endpoint(
    bp,
    "/discrepancies/<uuid:discrepancy_id>/resolve",
    "POST",
    summary="Resolve or dismiss a discrepancy",
    tag="discrepancies",
    body=s.DiscrepancyResolveIn,
    response=s.DiscrepancyOut,
    roles=("reviewer",),
    errors=(401, 403, 404, 409, 422),
)
def resolve_discrepancy(discrepancy_id: uuid.UUID, body: s.DiscrepancyResolveIn):
    p = current_principal()
    org_id = resolve_org(p)
    disc = assess_svc.resolve_discrepancy(
        p, org_id, discrepancy_id, status=body.status, note=body.resolution_note
    )
    db.session.commit()
    return s.DiscrepancyOut.model_validate(disc)
