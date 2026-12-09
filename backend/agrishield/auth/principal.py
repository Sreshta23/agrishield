"""Request principal: verified identity + roles loaded from PostgreSQL (never from the token)."""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass, field

from flask import current_app, g, request
from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert

from ..errors import ApiError, Forbidden, ServiceUnavailable, Unauthorized
from ..extensions import db
from ..models import Profile, ProfileRole
from .tokens import TokenError, verify_access_token

log = logging.getLogger("agrishield.auth")

STAFF_ROLES = ("analyst", "reviewer", "admin")


@dataclass(frozen=True)
class Principal:
    profile_id: uuid.UUID
    status: str
    display_name: str | None
    memberships: dict[uuid.UUID, frozenset[str]] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        return self.status == "active"

    def roles_in(self, org_id: uuid.UUID) -> frozenset[str]:
        return self.memberships.get(org_id, frozenset()) if self.is_active else frozenset()

    def has_role(self, org_id: uuid.UUID, *roles: str) -> bool:
        return bool(self.roles_in(org_id) & set(roles))

    def is_staff(self, org_id: uuid.UUID) -> bool:
        return self.has_role(org_id, *STAFF_ROLES)


def _bearer_token() -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise Unauthorized()
    return token.strip()


def _principal_rows(profile_id: uuid.UUID):
    """Profile and its active roles in one query (one database round trip per request)."""
    return db.session.execute(
        select(Profile.id, Profile.status, Profile.display_name, ProfileRole.org_id, ProfileRole.role_code)
        .select_from(Profile)
        .outerjoin(ProfileRole, and_(ProfileRole.profile_id == Profile.id, ProfileRole.revoked_at.is_(None)))
        .where(Profile.id == profile_id)
    ).all()


def load_principal(profile_id: uuid.UUID, display_name: str | None = None) -> Principal:
    rows = _principal_rows(profile_id)
    if not rows:
        # Just-in-time provisioning: pending profile with no roles until an admin approves it.
        db.session.execute(
            insert(Profile)
            .values(id=profile_id, status="pending", display_name=display_name)
            .on_conflict_do_nothing(index_elements=["id"])
        )
        from ..services.audit import record_audit

        record_audit("profile.provisioned", "profile", profile_id, actor_id=profile_id, org_id=None)
        db.session.commit()
        rows = _principal_rows(profile_id)
        if not rows:  # provisioning insert was rejected: never proceed without a profile
            raise RuntimeError("profile provisioning failed")
    memberships: dict[uuid.UUID, set[str]] = defaultdict(set)
    for _pid, _status, _name, org_id, role in rows:
        if org_id is not None:
            memberships[org_id].add(role)
    first = rows[0]
    return Principal(
        profile_id=first.id,
        status=first.status,
        display_name=first.display_name,
        memberships={k: frozenset(v) for k, v in memberships.items()},
    )


def authenticate(allow_inactive: bool = False) -> Principal:
    settings = current_app.config["SETTINGS"]
    token = _bearer_token()
    try:
        verified = verify_access_token(token, settings)
    except TokenError as exc:
        log.info("token rejected", extra={"reason": exc.reason})
        if exc.reason == "jwks_unavailable":
            raise ServiceUnavailable("Identity verification is temporarily unavailable.") from exc
        raise Unauthorized("The access token is invalid or expired.", code="invalid_token") from exc

    principal = load_principal(verified.subject, verified.display_name)
    g.principal = principal
    g.verified_email = verified.email  # used only to show an access request to the approving admin
    if principal.status == "disabled":
        raise Forbidden("This account is disabled.", code="account_disabled")
    if principal.status == "pending" and not allow_inactive:
        raise Forbidden("This account is awaiting administrator approval.", code="account_pending")
    return principal


def current_principal() -> Principal:
    principal = getattr(g, "principal", None)
    if principal is None:
        raise ApiError("principal not loaded", status=500, code="internal_error")
    return principal
