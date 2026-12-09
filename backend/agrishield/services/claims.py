"""Claim lifecycle: explicit, role-gated, idempotent, audited state transitions.

Only human reviewers can approve or reject. No job, model or worker code path calls ``transition``.
The database trigger ``enforce_claim_rules`` enforces the same transition table.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from flask import g
from sqlalchemy import func, select

from ..auth.policy import claim_owned_by, deny, has_conflict_of_interest, load_claim
from ..auth.principal import Principal
from ..errors import ApiError, Conflict
from ..extensions import db
from ..models import ClaimDiscrepancy, ClaimStatusHistory, DamageAssessment, InsuranceClaim, ProcessingJob
from .audit import record_audit


@dataclass(frozen=True)
class Transition:
    sources: frozenset[str]
    target: str
    actor: str  # "owner" | "owner_or_analyst" | "reviewer"
    reason_required: bool = False


TRANSITIONS: dict[str, Transition] = {
    "submit": Transition(frozenset({"draft", "returned"}), "submitted", "owner_or_analyst"),
    "withdraw": Transition(frozenset({"draft", "submitted", "returned"}), "withdrawn", "owner"),
    "start_review": Transition(frozenset({"submitted"}), "under_review", "reviewer"),
    "return": Transition(frozenset({"under_review"}), "returned", "reviewer", reason_required=True),
    "approve": Transition(frozenset({"under_review"}), "approved", "reviewer", reason_required=True),
    "reject": Transition(frozenset({"under_review"}), "rejected", "reviewer", reason_required=True),
}
EDITABLE_STATUSES = {"draft", "returned"}


def new_claim_number() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return f"CLM-{datetime.now(UTC):%Y%m%d}-" + "".join(secrets.choice(alphabet) for _ in range(6))


def _actor_ok(principal: Principal, claim: InsuranceClaim, actor: str, owned: bool | None = None) -> bool:
    if actor == "reviewer":
        return principal.has_role(claim.org_id, "reviewer")
    owner = claim_owned_by(principal, claim) if owned is None else owned
    if actor == "owner":
        return owner
    return owner or principal.has_role(claim.org_id, "analyst")


def allowed_actions(principal: Principal, claim: InsuranceClaim, owned: bool | None = None) -> list[str]:
    """Actions the caller may take now (UI hint only; every action is re-authorized on request)."""
    owned = claim_owned_by(principal, claim) if owned is None else owned
    actions = []
    for name, t in TRANSITIONS.items():
        if claim.status in t.sources and _actor_ok(principal, claim, t.actor, owned):
            if t.actor == "reviewer" and has_conflict_of_interest(principal, claim):
                continue
            actions.append(name)
    if claim.status in EDITABLE_STATUSES and (owned or principal.has_role(claim.org_id, "analyst")):
        actions.append("edit")
    return actions


def _decision_preconditions(claim: InsuranceClaim, action: str) -> None:
    active_jobs = db.session.scalar(
        select(func.count())
        .select_from(ProcessingJob)
        .where(ProcessingJob.claim_id == claim.id, ProcessingJob.status.in_(("queued", "running")))
    )
    if active_jobs:
        raise Conflict("An assessment job for this claim is still in progress.", code="evidence_pending")
    if action != "approve":
        return
    open_disc = db.session.scalar(
        select(func.count())
        .select_from(ClaimDiscrepancy)
        .where(ClaimDiscrepancy.claim_id == claim.id, ClaimDiscrepancy.status == "open")
    )
    if open_disc:
        raise Conflict(
            "Resolve or dismiss all open discrepancies before approving.", code="open_discrepancies"
        )
    latest = db.session.execute(
        select(DamageAssessment)
        .where(DamageAssessment.claim_id == claim.id)
        .order_by(DamageAssessment.version.desc())
        .limit(1)
    ).scalar_one_or_none()
    if latest is not None and latest.review_status == "pending_review":
        raise Conflict(
            "The latest damage assessment must be human-reviewed before approval.",
            code="assessment_unreviewed",
        )


def transition(
    principal: Principal,
    org_id: uuid.UUID,
    claim_id: uuid.UUID,
    action: str,
    expected_version: int,
    reason: str | None,
    idempotency_key: str | None,
) -> tuple[InsuranceClaim, bool]:
    """Apply ``action``. Returns (claim, replayed). Caller commits."""
    t = TRANSITIONS.get(action)
    if t is None:
        raise ApiError("Unknown action.", code="invalid_action", status=422)
    claim = load_claim(principal, org_id, claim_id, for_update=True)

    if idempotency_key:
        prior = db.session.execute(
            select(ClaimStatusHistory).where(
                ClaimStatusHistory.claim_id == claim.id, ClaimStatusHistory.idempotency_key == idempotency_key
            )
        ).scalar_one_or_none()
        if prior is not None:
            if prior.action != action or prior.actor_id != principal.profile_id:
                raise Conflict(
                    "Idempotency-Key was already used for a different request.", code="idempotency_key_reused"
                )
            return claim, True

    if not _actor_ok(principal, claim, t.actor):
        raise deny(principal, action, "claim", claim.id)
    if t.actor == "reviewer" and has_conflict_of_interest(principal, claim):
        raise deny(principal, action, "claim", claim.id, "Reviewers cannot act on their own claims.")
    if claim.version != expected_version:
        raise Conflict(
            "The claim was changed by someone else; reload and retry.",
            code="version_conflict",
            details={"current_version": claim.version},
        )
    if claim.status not in t.sources:
        raise Conflict(
            f"Cannot {action.replace('_', ' ')} a claim that is {claim.status}.",
            code="invalid_transition",
            details={"status": claim.status},
        )
    if t.reason_required and not (reason and reason.strip()):
        raise ApiError("A reason is required for this action.", code="reason_required", status=422)
    if action in {"approve", "reject"}:
        _decision_preconditions(claim, action)

    previous = claim.status
    now = datetime.now(UTC)
    claim.status = t.target
    claim.version = claim.version + 1
    if t.target == "submitted":
        claim.submitted_at = now
    if t.target in {"approved", "rejected"}:
        claim.decided_at = now
        claim.decided_by = principal.profile_id
        claim.decision_reason = reason
    db.session.add(
        ClaimStatusHistory(
            claim_id=claim.id,
            from_status=previous,
            to_status=t.target,
            action=action,
            actor_id=principal.profile_id,
            reason=reason,
            idempotency_key=idempotency_key,
            correlation_id=getattr(g, "request_id", None),
        )
    )
    record_audit(
        f"claim.{action}",
        "claim",
        claim.id,
        org_id=org_id,
        metadata={
            "from_status": previous,
            "to_status": t.target,
            "version": claim.version,
            "reason_provided": bool(reason),
        },
    )
    db.session.flush()
    return claim, False
