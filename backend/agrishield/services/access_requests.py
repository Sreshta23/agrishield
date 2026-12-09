"""Self sign-up access requests: a person with a pending profile asks for one role; an organisation admin decides.

Approving grants the role (and activates the profile) exactly as a manual grant would, so every later permission
check is unchanged. A farmer approval also creates the linked farmer record. Admin is never self-requested.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from flask import current_app, g
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..auth.policy import deny
from ..auth.principal import Principal
from ..errors import Conflict, NotFound
from ..extensions import db
from ..models import AccessRequest, Farmer, Organization, Profile, ProfileRole
from .audit import record_audit


def signup_org() -> Organization | None:
    """The organisation new sign-ups ask to join: SIGNUP_ORG_SLUG, else the only organisation if there is one."""
    slug = current_app.config["SETTINGS"].signup_org_slug
    if slug:
        return db.session.execute(select(Organization).where(Organization.slug == slug)).scalar_one_or_none()
    orgs = db.session.execute(select(Organization).order_by(Organization.created_at).limit(2)).scalars().all()
    return orgs[0] if len(orgs) == 1 else None


def latest_request(profile_id: uuid.UUID, org_id: uuid.UUID) -> AccessRequest | None:
    return db.session.execute(
        select(AccessRequest)
        .where(AccessRequest.profile_id == profile_id, AccessRequest.org_id == org_id)
        .order_by(AccessRequest.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def create_request(principal: Principal, role: str, message: str | None) -> AccessRequest:
    org = signup_org()
    if org is None:
        raise Conflict("Sign-up is not open on this server.", code="signup_closed")
    if principal.memberships.get(org.id):
        raise Conflict("You already have access to this organisation.", code="already_member")
    current = latest_request(principal.profile_id, org.id)
    if current is not None and current.status == "pending":
        raise Conflict("Your request is already waiting for an administrator.", code="request_pending")
    profile = db.session.get(Profile, principal.profile_id)
    req = AccessRequest(
        profile_id=principal.profile_id,
        org_id=org.id,
        requested_role=role,
        full_name=(profile.display_name if profile else None) or principal.display_name,
        contact_email=getattr(g, "verified_email", None),
        message=message,
    )
    db.session.add(req)
    try:
        db.session.flush()
    except IntegrityError as exc:  # two tabs submitting at once: the partial unique index keeps one
        db.session.rollback()
        raise Conflict(
            "Your request is already waiting for an administrator.", code="request_pending"
        ) from exc
    record_audit("access.requested", "access_request", req.id, org_id=org.id, metadata={"role": role})
    db.session.commit()
    return req


def _pending_in_org(
    principal: Principal, org_id: uuid.UUID, request_id: uuid.UUID, action: str
) -> AccessRequest:
    req = db.session.get(AccessRequest, request_id)
    if req is None or req.org_id != org_id:
        raise NotFound()
    if req.profile_id == principal.profile_id:
        raise deny(
            principal, action, "access_request", request_id, "Administrators cannot decide their own request."
        )
    if req.status != "pending":
        raise Conflict(f"This request was already {req.status}.", code="request_decided")
    return req


def approve(
    principal: Principal, org_id: uuid.UUID, request_id: uuid.UUID, note: str | None
) -> AccessRequest:
    req = _pending_in_org(principal, org_id, request_id, "admin.approve_access")
    profile = db.session.get(Profile, req.profile_id)
    if profile is None:
        raise NotFound()
    if profile.status == "disabled":
        raise Conflict("Re-enable the profile before approving its request.", code="profile_disabled")
    now = datetime.now(UTC)
    has_role = db.session.execute(
        select(ProfileRole.id).where(
            ProfileRole.profile_id == profile.id,
            ProfileRole.org_id == org_id,
            ProfileRole.role_code == req.requested_role,
            ProfileRole.revoked_at.is_(None),
        )
    ).first()
    if has_role is None:
        db.session.add(
            ProfileRole(
                profile_id=profile.id,
                org_id=org_id,
                role_code=req.requested_role,
                granted_by=principal.profile_id,
            )
        )
        record_audit(
            "admin.role_granted", "profile", profile.id, org_id=org_id, metadata={"role": req.requested_role}
        )
    if profile.status == "pending":
        profile.status = "active"
        record_audit("admin.profile_activated", "profile", profile.id, org_id=org_id)
    if not profile.display_name and req.full_name:
        profile.display_name = req.full_name
    if req.requested_role == "farmer":
        linked = db.session.execute(
            select(Farmer.id).where(
                Farmer.org_id == org_id, Farmer.profile_id == profile.id, Farmer.deleted_at.is_(None)
            )
        ).first()
        if linked is None:
            farmer = Farmer(
                org_id=org_id,
                profile_id=profile.id,
                external_ref=f"SELF-{profile.id.hex[:10].upper()}",
                display_name=req.full_name,
                created_by=principal.profile_id,
            )
            db.session.add(farmer)
            db.session.flush()
            record_audit("farmer.created", "farmer", farmer.id, org_id=org_id)
    req.status, req.decided_by, req.decided_at, req.decision_note = (
        "approved",
        principal.profile_id,
        now,
        note,
    )
    record_audit(
        "admin.access_approved",
        "access_request",
        req.id,
        org_id=org_id,
        metadata={"role": req.requested_role},
    )
    db.session.commit()
    return req


def reject(principal: Principal, org_id: uuid.UUID, request_id: uuid.UUID, note: str) -> AccessRequest:
    req = _pending_in_org(principal, org_id, request_id, "admin.reject_access")
    req.status, req.decided_by, req.decided_at, req.decision_note = (
        "rejected",
        principal.profile_id,
        datetime.now(UTC),
        note,
    )
    record_audit(
        "admin.access_rejected",
        "access_request",
        req.id,
        org_id=org_id,
        metadata={"role": req.requested_role, "reason_provided": True},
    )
    db.session.commit()
    return req
