"""Authorization policy: organization resolution and object-level access checks.

Rule of thumb: objects in another organization, or objects a farmer does not own, raise NotFound
(no existence disclosure). Visible objects the caller may not act on raise Forbidden.
"""

from __future__ import annotations

import logging
import uuid
from typing import TypeVar

from flask import request
from sqlalchemy import select

from ..errors import ApiError, Forbidden, NotFound
from ..extensions import db
from ..models import AgriculturalField, Farmer, InsuranceClaim
from .principal import Principal

log = logging.getLogger("agrishield.authz")
T = TypeVar("T")


def deny(
    principal: Principal,
    action: str,
    target_type: str,
    target_id: object | None = None,
    message: str | None = None,
) -> Forbidden:
    log.warning(
        "authorization denied",
        extra={
            "actor": str(principal.profile_id),
            "action": action,
            "target_type": target_type,
            "target_id": str(target_id) if target_id else None,
        },
    )
    return Forbidden(message) if message else Forbidden()


def resolve_org(principal: Principal) -> uuid.UUID:
    """Resolve the active organization from ``X-Org-Id`` or the caller's single membership."""
    raw = request.headers.get("X-Org-Id")
    orgs = [org for org, roles in principal.memberships.items() if roles] if principal.is_active else []
    if raw:
        try:
            org_id = uuid.UUID(raw)
        except ValueError as exc:
            raise ApiError("X-Org-Id must be a UUID.", code="invalid_org_header", status=400) from exc
        if org_id not in orgs:
            raise Forbidden("You are not a member of this organization.", code="not_a_member")
        return org_id
    if len(orgs) == 1:
        return orgs[0]
    if not orgs:
        raise Forbidden("You have no active role in any organization.", code="no_membership")
    raise ApiError("Specify the organization with the X-Org-Id header.", code="org_required", status=400)


def require_role(principal: Principal, org_id: uuid.UUID, *roles: str, action: str) -> None:
    if not principal.has_role(org_id, *roles):
        raise deny(principal, action, "organization", org_id)


def owns_farmer(principal: Principal, farmer: Farmer) -> bool:
    return (
        farmer.profile_id == principal.profile_id
        and farmer.deleted_at is None
        and principal.has_role(farmer.org_id, "farmer")
    )


def get_in_org(model: type[T], obj_id: uuid.UUID, org_id: uuid.UUID) -> T:
    obj = db.session.get(model, obj_id)
    if obj is None or getattr(obj, "org_id", None) != org_id or getattr(obj, "deleted_at", None) is not None:
        raise NotFound()
    return obj


def load_farmer(principal: Principal, org_id: uuid.UUID, farmer_id: uuid.UUID) -> Farmer:
    farmer = get_in_org(Farmer, farmer_id, org_id)
    if principal.is_staff(org_id) or owns_farmer(principal, farmer):
        return farmer
    raise NotFound()


def load_field(principal: Principal, org_id: uuid.UUID, field_id: uuid.UUID) -> AgriculturalField:
    field = get_in_org(AgriculturalField, field_id, org_id)
    if principal.is_staff(org_id):
        return field
    farmer = db.session.get(Farmer, field.farmer_id)
    if farmer is not None and owns_farmer(principal, farmer):
        return field
    raise NotFound()


def load_claim(
    principal: Principal, org_id: uuid.UUID, claim_id: uuid.UUID, *, for_update: bool = False
) -> InsuranceClaim:
    stmt = select(InsuranceClaim).where(InsuranceClaim.id == claim_id, InsuranceClaim.org_id == org_id)
    if for_update:
        stmt = stmt.with_for_update()
    claim = db.session.execute(stmt).scalar_one_or_none()
    if claim is None:
        raise NotFound()
    if principal.is_staff(org_id) or claim_owned_by(principal, claim):
        return claim
    raise NotFound()


def has_conflict_of_interest(principal: Principal, claim: InsuranceClaim) -> bool:
    """True when the claim's farmer record is linked to the caller's profile, whatever their roles."""
    farmer = db.session.get(Farmer, claim.farmer_id)
    return farmer is not None and farmer.profile_id == principal.profile_id


def claim_owned_by(principal: Principal, claim: InsuranceClaim) -> bool:
    farmer = db.session.get(Farmer, claim.farmer_id)
    return farmer is not None and owns_farmer(principal, farmer)


def require_staff_claim_access(
    principal: Principal, org_id: uuid.UUID, claim_id: uuid.UUID, *roles: str, action: str
) -> InsuranceClaim:
    """Load a claim for an evidence operation restricted to staff roles (farmers get 404/403)."""
    claim = load_claim(principal, org_id, claim_id)
    allowed = roles or ("analyst", "reviewer", "admin")
    if not principal.has_role(org_id, *allowed):
        raise deny(principal, action, "claim", claim_id)
    return claim
