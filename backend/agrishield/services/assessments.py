"""Human review of model assessments (append-only versions) and discrepancy handling."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from flask import g
from sqlalchemy import func, select

from ..auth.policy import deny, get_in_org, has_conflict_of_interest, load_claim
from ..auth.principal import Principal
from ..errors import Conflict, NotFound
from ..extensions import db
from ..models import AssessmentReview, ClaimDiscrepancy, DamageAssessment
from .audit import record_audit

REVIEW_STATUS_FOR_ACTION = {
    "accept": "accepted",
    "correct": "corrected",
    "reject_evidence": "evidence_rejected",
}
DECISION_SUPPORT_NOTICE = (
    "Model output is decision-support evidence. It does not determine eligibility or payout; "
    "an authorized human reviewer makes the claim decision."
)


def review_assessment(
    principal: Principal,
    org_id: uuid.UUID,
    assessment_id: uuid.UUID,
    *,
    action: str,
    notes: str,
    corrected_area: float | None,
    corrected_severity: str | None,
) -> AssessmentReview:
    if not principal.has_role(org_id, "reviewer"):
        raise deny(principal, "assessment.review", "damage_assessment", assessment_id)
    assessment = db.session.execute(
        select(DamageAssessment)
        .where(DamageAssessment.id == assessment_id, DamageAssessment.org_id == org_id)
        .with_for_update()
    ).scalar_one_or_none()
    if assessment is None:
        raise NotFound()
    claim = load_claim(principal, org_id, assessment.claim_id)
    if has_conflict_of_interest(principal, claim):
        raise deny(
            principal,
            "assessment.review",
            "damage_assessment",
            assessment_id,
            "Reviewers cannot review evidence for their own claims.",
        )
    if claim.status != "under_review":
        raise Conflict(
            "Assessments can be reviewed only while the claim is under review.", code="claim_not_under_review"
        )
    if corrected_area is not None and corrected_area > float(assessment.field_area_m2) * 1.05:
        raise Conflict(
            "Corrected affected area cannot exceed the field area.", code="correction_out_of_range"
        )
    version = (
        db.session.scalar(
            select(func.max(AssessmentReview.review_version)).where(
                AssessmentReview.assessment_id == assessment.id
            )
        )
        or 0
    ) + 1
    review = AssessmentReview(
        assessment_id=assessment.id,
        review_version=version,
        reviewer_id=principal.profile_id,
        action=action,
        corrected_affected_area_m2=corrected_area,
        corrected_severity=corrected_severity,
        notes=notes,
        correlation_id=getattr(g, "request_id", None),
    )
    db.session.add(review)
    assessment.review_status = REVIEW_STATUS_FOR_ACTION[action]
    db.session.flush()
    record_audit(
        "assessment.reviewed",
        "damage_assessment",
        assessment.id,
        org_id=org_id,
        metadata={"review_action": action, "version": version, "assessment_version": assessment.version},
    )
    return review


def latest_review(assessment_id: uuid.UUID) -> AssessmentReview | None:
    return db.session.execute(
        select(AssessmentReview)
        .where(AssessmentReview.assessment_id == assessment_id)
        .order_by(AssessmentReview.review_version.desc())
        .limit(1)
    ).scalar_one_or_none()


def create_discrepancy(
    principal: Principal,
    org_id: uuid.UUID,
    claim_id: uuid.UUID,
    *,
    category: str,
    severity: str,
    description: str,
    assessment_id: uuid.UUID | None,
) -> ClaimDiscrepancy:
    claim = load_claim(principal, org_id, claim_id)
    if not principal.has_role(org_id, "analyst", "reviewer"):
        raise deny(principal, "discrepancy.create", "claim", claim_id)
    if claim.status in {"approved", "rejected", "withdrawn"}:
        raise Conflict("Claim is closed.", code="claim_closed")
    if assessment_id is not None:
        assessment = get_in_org(DamageAssessment, assessment_id, org_id)
        if assessment.claim_id != claim.id:
            raise NotFound()
    disc = ClaimDiscrepancy(
        org_id=org_id,
        claim_id=claim.id,
        assessment_id=assessment_id,
        category=category,
        severity=severity,
        description=description,
        created_by=principal.profile_id,
    )
    db.session.add(disc)
    db.session.flush()
    record_audit(
        "discrepancy.created",
        "claim_discrepancy",
        disc.id,
        org_id=org_id,
        metadata={"category": category, "severity": severity},
    )
    return disc


def resolve_discrepancy(
    principal: Principal, org_id: uuid.UUID, discrepancy_id: uuid.UUID, *, status: str, note: str
) -> ClaimDiscrepancy:
    if not principal.has_role(org_id, "reviewer"):
        raise deny(principal, "discrepancy.resolve", "claim_discrepancy", discrepancy_id)
    disc = db.session.execute(
        select(ClaimDiscrepancy)
        .where(ClaimDiscrepancy.id == discrepancy_id, ClaimDiscrepancy.org_id == org_id)
        .with_for_update()
    ).scalar_one_or_none()
    if disc is None:
        raise NotFound()
    if disc.status != "open":
        raise Conflict("Discrepancy is already closed.", code="discrepancy_closed")
    disc.status = status
    disc.resolution_note = note
    disc.resolved_by = principal.profile_id
    disc.resolved_at = datetime.now(UTC)
    record_audit(
        f"discrepancy.{status}", "claim_discrepancy", disc.id, org_id=org_id, metadata={"status": status}
    )
    return disc
