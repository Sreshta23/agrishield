"""Health, identity, administration, farmers, fields and events."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

from alembic.script import ScriptDirectory
from flask import Blueprint, current_app, g, request
from sqlalchemy import and_, select, text

from ...auth.policy import deny, get_in_org, load_farmer, load_field, owns_farmer, require_role, resolve_org
from ...auth.principal import current_principal, load_principal
from ...auth.tokens import issue_dev_token
from ...errors import ApiError, Conflict, NotFound, ValidationFailed
from ...extensions import db
from ...models import (
    AccessRequest,
    AgriculturalField,
    DisasterEvent,
    Farmer,
    InsuranceClaim,
    Organization,
    Profile,
    ProfileRole,
)
from ...services import access_requests
from ...services.audit import record_audit
from ...services.boundary_import import import_boundaries
from ...services.geometry import GeometryError, validate_boundary
from ...services.uploads import UploadRejected
from .. import schemas as s
from ..contract import endpoint
from ..serializers import event_out, farmer_out, field_out, paginate

health = Blueprint("health", __name__)
bp = Blueprint("core_v1", __name__, url_prefix="/api/v1")


# ---- health --------------------------------------------------------------------------------------
@endpoint(health, "/healthz", "GET", summary="Liveness probe", tag="ops", auth=False, response=s.HealthOut)
def healthz():
    return s.HealthOut(status="ok")


def _head_revision() -> str | None:
    migrations_dir = current_app.extensions["migrate"].directory
    script = ScriptDirectory(os.path.abspath(migrations_dir))
    return script.get_current_head()


@endpoint(
    health,
    "/readyz",
    "GET",
    summary="Readiness probe (database + migrations)",
    tag="ops",
    auth=False,
    response=s.ReadyOut,
    errors=(503,),
)
def readyz():
    checks: dict[str, str] = {}
    try:
        current = db.session.execute(text("SELECT version_num FROM alembic_version")).scalar()
        checks["database"] = "ok"
        checks["migrations"] = "current" if current == _head_revision() else "pending"
    except Exception:  # noqa: BLE001 - readiness must not leak error details
        db.session.rollback()
        checks["database"] = "unavailable"
    ready = checks.get("database") == "ok" and checks.get("migrations") == "current"
    return s.ReadyOut(status="ready" if ready else "not_ready", checks=checks), 200 if ready else 503


# ---- auth helpers --------------------------------------------------------------------------------
@endpoint(
    bp,
    "/auth/config",
    "GET",
    summary="Public authentication configuration",
    tag="auth",
    auth=False,
    response=s.AuthConfigOut,
)
def auth_config():
    settings = current_app.config["SETTINGS"]
    return s.AuthConfigOut(
        dev_login_enabled=settings.allows_dev_login,
        oidc_issuer_configured=bool(settings.jwt_issuer),
    )


def _require_dev_login():
    settings = current_app.config["SETTINGS"]
    if not settings.allows_dev_login:
        raise NotFound()
    return settings


@endpoint(
    bp,
    "/dev/users",
    "GET",
    summary="List local seed users (development only)",
    tag="dev",
    auth=False,
    response=s.DevUsersOut,
    errors=(404,),
)
def dev_users():
    _require_dev_login()
    # Disabled accounts are not offered as sign-in shortcuts. One query: profiles with their active roles.
    rows = db.session.execute(
        select(Profile.id, Profile.display_name, Profile.status, ProfileRole.role_code)
        .select_from(Profile)
        .outerjoin(ProfileRole, and_(ProfileRole.profile_id == Profile.id, ProfileRole.revoked_at.is_(None)))
        .where(Profile.status != "disabled")
        .order_by(Profile.display_name, Profile.id)
    ).all()
    users: dict[uuid.UUID, dict] = {}
    for pid, name, status, role in rows:
        u = users.setdefault(pid, {"display_name": name, "status": status, "roles": set()})
        if role:
            u["roles"].add(role)
    items = [
        s.DevUserOut(
            profile_id=pid, display_name=u["display_name"], status=u["status"], roles=sorted(u["roles"])
        )
        for pid, u in users.items()
    ]
    return s.DevUsersOut(items=items)


@endpoint(
    bp,
    "/dev/login",
    "POST",
    summary="Issue a locally-signed token (development only)",
    tag="dev",
    auth=False,
    body=s.DevLoginIn,
    response=s.TokenOut,
    limit="20/minute",
    errors=(404,),
)
def dev_login(body: s.DevLoginIn):
    settings = _require_dev_login()
    if db.session.get(Profile, body.profile_id) is None:
        raise NotFound()
    return s.TokenOut(access_token=issue_dev_token(settings, body.profile_id), expires_in=3600)


# ---- me ------------------------------------------------------------------------------------------
@endpoint(
    bp,
    "/me",
    "GET",
    summary="Current profile and memberships",
    tag="me",
    response=s.MeOut,
    allow_inactive=True,
    errors=(401, 403),
)
def me():
    p = current_principal()
    orgs = {
        o.id: o
        for o in db.session.execute(
            select(Organization).where(Organization.id.in_(list(p.memberships)))
        ).scalars()
    }
    memberships = [
        s.MembershipOut(org_id=oid, org_name=orgs[oid].name, org_slug=orgs[oid].slug, roles=sorted(roles))
        for oid, roles in p.memberships.items()
        if oid in orgs
    ]
    return s.MeOut(
        id=p.profile_id,
        display_name=p.display_name,
        status=p.status,
        memberships=sorted(memberships, key=lambda m: m.org_name),
    )


@endpoint(
    bp,
    "/me",
    "PATCH",
    summary="Update own display name",
    tag="me",
    body=s.ProfileDisplayNameIn,
    response=s.MeOut,
    allow_inactive=True,
    errors=(401, 403, 422),
)
def update_me(body: s.ProfileDisplayNameIn):
    p = current_principal()
    profile = db.session.get(Profile, p.profile_id)
    profile.display_name = body.display_name
    record_audit(
        "profile.updated", "profile", p.profile_id, org_id=None, metadata={"fields_changed": ["display_name"]}
    )
    db.session.commit()
    g.principal = load_principal(p.profile_id)
    return me.__wrapped__()


# ---- admin ---------------------------------------------------------------------------------------
def _admin_profile_out(profile: Profile, org_id: uuid.UUID) -> s.AdminProfileOut:
    roles = (
        db.session.execute(
            select(ProfileRole.role_code).where(
                ProfileRole.profile_id == profile.id,
                ProfileRole.org_id == org_id,
                ProfileRole.revoked_at.is_(None),
            )
        )
        .scalars()
        .all()
    )
    return s.AdminProfileOut(
        id=profile.id,
        display_name=profile.display_name,
        status=profile.status,
        roles=sorted(roles),
        created_at=profile.created_at,
    )


@endpoint(
    bp,
    "/admin/profiles",
    "GET",
    summary="List organization members",
    tag="admin",
    query=s.ProfileQuery,
    response=s.Page[s.AdminProfileOut],
    roles=("admin",),
    errors=(401, 403),
)
def admin_profiles(query: s.ProfileQuery):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="admin.list_profiles")
    member_ids = select(ProfileRole.profile_id).where(ProfileRole.org_id == org_id)
    stmt = select(Profile).where(Profile.id.in_(member_ids)).order_by(Profile.created_at)
    if query.status:
        stmt = stmt.where(Profile.status == query.status)
    rows, total = paginate(stmt, query)
    return s.Page[s.AdminProfileOut](
        items=[_admin_profile_out(r[0], org_id) for r in rows],
        page=query.page,
        page_size=query.page_size,
        total=total,
    )


@endpoint(
    bp,
    "/admin/profiles/<uuid:profile_id>/roles",
    "POST",
    summary="Grant a role in the organization",
    tag="admin",
    body=s.RoleGrantIn,
    response=s.AdminProfileOut,
    roles=("admin",),
    status=200,
    description="Granting a role to a pending profile activates it. Admins cannot change their own roles.",
    errors=(401, 403, 404, 409),
)
def grant_role(profile_id: uuid.UUID, body: s.RoleGrantIn):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="admin.grant_role")
    if profile_id == p.profile_id:
        raise deny(
            p, "admin.grant_role", "profile", profile_id, "Administrators cannot change their own roles."
        )
    profile = db.session.get(Profile, profile_id)
    if profile is None:
        raise NotFound()
    if profile.status == "disabled":
        raise Conflict("Re-enable the profile before granting roles.", code="profile_disabled")
    exists = db.session.execute(
        select(ProfileRole).where(
            ProfileRole.profile_id == profile_id,
            ProfileRole.org_id == org_id,
            ProfileRole.role_code == body.role,
            ProfileRole.revoked_at.is_(None),
        )
    ).scalar_one_or_none()
    if exists is None:
        db.session.add(
            ProfileRole(profile_id=profile_id, org_id=org_id, role_code=body.role, granted_by=p.profile_id)
        )
        record_audit("admin.role_granted", "profile", profile_id, org_id=org_id, metadata={"role": body.role})
    if profile.status == "pending":
        profile.status = "active"
        record_audit("admin.profile_activated", "profile", profile_id, org_id=org_id)
    db.session.commit()
    return _admin_profile_out(profile, org_id)


@endpoint(
    bp,
    "/admin/profiles/<uuid:profile_id>/roles/<string:role>",
    "DELETE",
    summary="Revoke a role in the organization",
    tag="admin",
    response=s.AdminProfileOut,
    roles=("admin",),
    errors=(401, 403, 404),
)
def revoke_role(profile_id: uuid.UUID, role: str):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="admin.revoke_role")
    if profile_id == p.profile_id:
        raise deny(
            p, "admin.revoke_role", "profile", profile_id, "Administrators cannot change their own roles."
        )
    assignment = db.session.execute(
        select(ProfileRole).where(
            ProfileRole.profile_id == profile_id,
            ProfileRole.org_id == org_id,
            ProfileRole.role_code == role,
            ProfileRole.revoked_at.is_(None),
        )
    ).scalar_one_or_none()
    if assignment is None:
        raise NotFound()
    assignment.revoked_at = datetime.now(UTC)
    assignment.revoked_by = p.profile_id
    record_audit("admin.role_revoked", "profile", profile_id, org_id=org_id, metadata={"role": role})
    db.session.commit()
    return _admin_profile_out(db.session.get(Profile, profile_id), org_id)


# ---- access requests (self sign-up) ---------------------------------------------------------------
def _access_out(r) -> s.AccessRequestOut:
    return s.AccessRequestOut.model_validate(r)


@endpoint(
    bp,
    "/me/access-request",
    "GET",
    summary="My latest access request",
    tag="me",
    response=s.MyAccessRequestOut,
    allow_inactive=True,
    errors=(401, 403),
)
def my_access_request():
    p = current_principal()
    org = access_requests.signup_org()
    req = access_requests.latest_request(p.profile_id, org.id) if org else None
    return s.MyAccessRequestOut(
        signup_open=org is not None,
        org_name=org.name if org else None,
        request=_access_out(req) if req else None,
    )


@endpoint(
    bp,
    "/me/access-request",
    "POST",
    summary="Ask an administrator for a role",
    tag="me",
    body=s.AccessRequestIn,
    response=s.AccessRequestOut,
    status=201,
    allow_inactive=True,
    limit="10/hour",
    description="One pending request at a time. Admin cannot be requested; an administrator grants it directly.",
    errors=(401, 403, 409, 422),
)
def create_access_request(body: s.AccessRequestIn):
    return _access_out(access_requests.create_request(current_principal(), body.role, body.message))


@endpoint(
    bp,
    "/admin/access-requests",
    "GET",
    summary="List access requests for the organization",
    tag="admin",
    query=s.AccessRequestQuery,
    response=s.Page[s.AccessRequestOut],
    roles=("admin",),
    errors=(401, 403),
)
def admin_access_requests(query: s.AccessRequestQuery):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="admin.list_access_requests")
    stmt = (
        select(AccessRequest).where(AccessRequest.org_id == org_id).order_by(AccessRequest.created_at.desc())
    )
    if query.status:
        stmt = stmt.where(AccessRequest.status == query.status)
    rows, total = paginate(stmt, query)
    return s.Page[s.AccessRequestOut](
        items=[_access_out(r[0]) for r in rows], page=query.page, page_size=query.page_size, total=total
    )


@endpoint(
    bp,
    "/admin/access-requests/<uuid:request_id>/approve",
    "POST",
    summary="Approve an access request (grants the requested role)",
    tag="admin",
    body=s.AccessApproveIn,
    response=s.AccessRequestOut,
    roles=("admin",),
    description="Grants the role, activates the profile and, for farmers, creates the linked farmer record.",
    errors=(401, 403, 404, 409),
)
def approve_access_request(request_id: uuid.UUID, body: s.AccessApproveIn):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="admin.approve_access")
    return _access_out(access_requests.approve(p, org_id, request_id, body.note))


@endpoint(
    bp,
    "/admin/access-requests/<uuid:request_id>/reject",
    "POST",
    summary="Reject an access request",
    tag="admin",
    body=s.AccessRejectIn,
    response=s.AccessRequestOut,
    roles=("admin",),
    description="A note is required; the person sees it and may send a new request.",
    errors=(401, 403, 404, 409, 422),
)
def reject_access_request(request_id: uuid.UUID, body: s.AccessRejectIn):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="admin.reject_access")
    return _access_out(access_requests.reject(p, org_id, request_id, body.note))


@endpoint(
    bp,
    "/admin/profiles/<uuid:profile_id>/status",
    "POST",
    summary="Enable or disable a member",
    tag="admin",
    body=s.ProfileStatusIn,
    response=s.AdminProfileOut,
    roles=("admin",),
    description="Disabling is global for the identity and takes effect on the next request.",
    errors=(401, 403, 404),
)
def set_status(profile_id: uuid.UUID, body: s.ProfileStatusIn):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "admin", action="admin.set_status")
    if profile_id == p.profile_id:
        raise deny(
            p, "admin.set_status", "profile", profile_id, "Administrators cannot change their own status."
        )
    member = db.session.execute(
        select(ProfileRole.id)
        .where(ProfileRole.profile_id == profile_id, ProfileRole.org_id == org_id)
        .limit(1)
    ).scalar_one_or_none()
    profile = db.session.get(Profile, profile_id)
    if member is None or profile is None:
        raise NotFound()
    profile.status = body.status
    profile.disabled_at = datetime.now(UTC) if body.status == "disabled" else None
    record_audit(
        "admin.profile_status_changed", "profile", profile_id, org_id=org_id, metadata={"status": body.status}
    )
    db.session.commit()
    return _admin_profile_out(profile, org_id)


# ---- farmers -------------------------------------------------------------------------------------
@endpoint(
    bp,
    "/farmers",
    "GET",
    summary="List farmers (staff: organization; farmer: own)",
    tag="farmers",
    query=s.FarmerQuery,
    response=s.Page[s.FarmerOut],
    errors=(401, 403),
)
def list_farmers(query: s.FarmerQuery):
    p = current_principal()
    org_id = resolve_org(p)
    stmt = (
        select(Farmer)
        .where(Farmer.org_id == org_id, Farmer.deleted_at.is_(None))
        .order_by(Farmer.external_ref)
    )
    if not p.is_staff(org_id):
        stmt = stmt.where(Farmer.profile_id == p.profile_id)
    if query.q:
        stmt = stmt.where(Farmer.external_ref.ilike(query.q.replace("%", r"\%").replace("_", r"\_") + "%"))
    rows, total = paginate(stmt, query)
    return s.Page[s.FarmerOut](
        items=[farmer_out(r[0]) for r in rows], page=query.page, page_size=query.page_size, total=total
    )


@endpoint(
    bp,
    "/farmers",
    "POST",
    summary="Register a farmer record",
    tag="farmers",
    body=s.FarmerIn,
    response=s.FarmerOut,
    status=201,
    roles=("analyst", "admin"),
    errors=(401, 403, 404, 409, 422),
)
def create_farmer(body: s.FarmerIn):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", "admin", action="farmer.create")
    if body.profile_id is not None and db.session.get(Profile, body.profile_id) is None:
        raise NotFound("The linked profile does not exist.")
    dup = db.session.execute(
        select(Farmer.id).where(Farmer.org_id == org_id, Farmer.external_ref == body.external_ref)
    ).scalar_one_or_none()
    if dup:
        raise Conflict("A farmer with this reference already exists.", code="duplicate_external_ref")
    farmer = Farmer(
        org_id=org_id,
        external_ref=body.external_ref,
        display_name=body.display_name,
        profile_id=body.profile_id,
        consent_reference=body.consent_reference,
        consent_recorded_at=datetime.now(UTC) if body.consent_reference else None,
        created_by=p.profile_id,
    )
    db.session.add(farmer)
    db.session.flush()
    record_audit("farmer.created", "farmer", farmer.id, org_id=org_id)
    db.session.commit()
    return farmer_out(farmer)


@endpoint(
    bp,
    "/farmers/<uuid:farmer_id>",
    "GET",
    summary="Get a farmer record",
    tag="farmers",
    response=s.FarmerOut,
    errors=(401, 403, 404),
)
def get_farmer(farmer_id: uuid.UUID):
    p = current_principal()
    return farmer_out(load_farmer(p, resolve_org(p), farmer_id))


# ---- fields --------------------------------------------------------------------------------------
@endpoint(
    bp,
    "/fields/validate",
    "POST",
    summary="Validate a boundary and compute geodesic area (no save)",
    tag="fields",
    body=s.GeometryIn,
    response=s.GeometryCheckOut,
    errors=(401, 403),
)
def validate_field_geometry(body: s.GeometryIn):
    p = current_principal()
    resolve_org(p)
    try:
        geo = validate_boundary(body.boundary)
    except GeometryError as exc:
        return s.GeometryCheckOut(valid=False, errors=[str(exc)])
    return s.GeometryCheckOut(
        valid=True,
        area_m2=geo.area_m2,
        area_ha=round(geo.area_m2 / 10_000, 4),
        area_method=geo.area_method,
        bbox=geo.bbox,
        centroid=geo.centroid,
        notes=geo.notes,
    )


@endpoint(
    bp,
    "/fields/import-boundary",
    "POST",
    summary="Read field boundaries from a GIS file (multipart 'file'; no save)",
    tag="fields",
    response=s.BoundaryImportOut,
    roles=("farmer", "analyst"),
    multipart=True,
    limit="20/minute",
    description="Accepts a zipped Shapefile (with .prj), GeoJSON, KML or GeoPackage up to 20 MiB. GeoPandas "
    "reads the file and reprojects it to WGS84; each polygon is validated like a drawn boundary. Up to 50 "
    "candidates are returned for the user to pick from. Nothing is stored.",
    errors=(401, 403, 413, 422, 429),
)
def import_field_boundary():
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "farmer", "analyst", action="field.import_boundary")
    upload = request.files.get("file")
    if upload is None:
        raise ApiError("Send the file as multipart form field 'file'.", code="file_required", status=422)
    data = upload.stream.read(21 * 1024 * 1024)
    try:
        result = import_boundaries(data, upload.filename or "")
    except UploadRejected as exc:
        raise ApiError(str(exc), code="boundary_import_rejected", status=422) from exc
    return s.BoundaryImportOut.model_validate(result)


def _geometry_or_422(boundary):
    try:
        return validate_boundary(boundary)
    except GeometryError as exc:
        raise ValidationFailed(
            str(exc), code="invalid_geometry", details=[{"loc": "boundary", "msg": str(exc)}]
        ) from exc


@endpoint(
    bp,
    "/fields",
    "GET",
    summary="List fields",
    tag="fields",
    query=s.FieldQuery,
    response=s.Page[s.FieldOut],
    errors=(401, 403),
)
def list_fields(query: s.FieldQuery):
    p = current_principal()
    org_id = resolve_org(p)
    stmt = (
        select(AgriculturalField)
        .join(Farmer, Farmer.id == AgriculturalField.farmer_id)
        .where(AgriculturalField.org_id == org_id, AgriculturalField.deleted_at.is_(None))
        .order_by(AgriculturalField.created_at.desc())
    )
    if not p.is_staff(org_id):
        stmt = stmt.where(Farmer.profile_id == p.profile_id, Farmer.deleted_at.is_(None))
    if query.farmer_id:
        stmt = stmt.where(AgriculturalField.farmer_id == query.farmer_id)
    rows, total = paginate(stmt, query)
    return s.Page[s.FieldOut](
        items=[field_out(r[0]) for r in rows], page=query.page, page_size=query.page_size, total=total
    )


@endpoint(
    bp,
    "/fields",
    "POST",
    summary="Register a field boundary",
    tag="fields",
    body=s.FieldIn,
    response=s.FieldOut,
    status=201,
    roles=("farmer", "analyst"),
    errors=(401, 403, 404, 422),
)
def create_field(body: s.FieldIn):
    p = current_principal()
    org_id = resolve_org(p)
    farmer = load_farmer(p, org_id, body.farmer_id)
    if not (p.has_role(org_id, "analyst") or owns_farmer(p, farmer)):
        raise deny(p, "field.create", "farmer", farmer.id)
    geo = _geometry_or_422(body.boundary)
    field = AgriculturalField(
        org_id=org_id,
        farmer_id=farmer.id,
        name=body.name,
        boundary_geojson=geo.geojson,
        area_m2=geo.area_m2,
        area_method=geo.area_method,
        bbox=geo.bbox,
        centroid_lon=geo.centroid[0],
        centroid_lat=geo.centroid[1],
        validation_status=geo.status,
        validation_notes=geo.notes,
        created_by=p.profile_id,
    )
    db.session.add(field)
    db.session.flush()
    record_audit("field.created", "field", field.id, org_id=org_id)
    db.session.commit()
    return field_out(field)


@endpoint(
    bp,
    "/fields/<uuid:field_id>",
    "GET",
    summary="Get a field",
    tag="fields",
    response=s.FieldOut,
    errors=(401, 403, 404),
)
def get_field(field_id: uuid.UUID):
    p = current_principal()
    return field_out(load_field(p, resolve_org(p), field_id))


@endpoint(
    bp,
    "/fields/<uuid:field_id>",
    "PATCH",
    summary="Rename a field or correct its boundary",
    tag="fields",
    body=s.FieldPatch,
    response=s.FieldOut,
    errors=(401, 403, 404, 409, 422),
    description="Boundaries are locked once the field is referenced by a non-draft claim.",
)
def update_field(field_id: uuid.UUID, body: s.FieldPatch):
    p = current_principal()
    org_id = resolve_org(p)
    field = load_field(p, org_id, field_id)
    farmer = db.session.get(Farmer, field.farmer_id)
    if not (p.has_role(org_id, "analyst") or owns_farmer(p, farmer)):
        raise deny(p, "field.update", "field", field.id)
    changed = []
    if body.name is not None:
        field.name = body.name
        changed.append("name")
    if body.boundary is not None:
        locked = db.session.execute(
            select(InsuranceClaim.id)
            .where(InsuranceClaim.field_id == field.id, InsuranceClaim.status != "draft")
            .limit(1)
        ).scalar_one_or_none()
        if locked:
            raise Conflict(
                "The boundary is evidence for a submitted claim and cannot be changed.", code="field_locked"
            )
        geo = _geometry_or_422(body.boundary)
        field.boundary_geojson, field.area_m2, field.bbox = geo.geojson, geo.area_m2, geo.bbox
        field.centroid_lon, field.centroid_lat = geo.centroid
        field.validation_status, field.validation_notes = geo.status, geo.notes
        changed.append("boundary")
    record_audit("field.updated", "field", field.id, org_id=org_id, metadata={"fields_changed": changed})
    db.session.commit()
    return field_out(field)


# ---- events --------------------------------------------------------------------------------------
@endpoint(
    bp,
    "/events",
    "GET",
    summary="List disaster events",
    tag="events",
    query=s.EventQuery,
    response=s.Page[s.EventOut],
    errors=(401, 403),
)
def list_events(query: s.EventQuery):
    p = current_principal()
    org_id = resolve_org(p)
    stmt = (
        select(DisasterEvent).where(DisasterEvent.org_id == org_id).order_by(DisasterEvent.started_on.desc())
    )
    if query.event_type:
        stmt = stmt.where(DisasterEvent.event_type == query.event_type)
    if query.status:
        stmt = stmt.where(DisasterEvent.status == query.status)
    rows, total = paginate(stmt, query)
    return s.Page[s.EventOut](
        items=[event_out(r[0]) for r in rows], page=query.page, page_size=query.page_size, total=total
    )


@endpoint(
    bp,
    "/events",
    "POST",
    summary="Record a disaster event",
    tag="events",
    body=s.EventIn,
    response=s.EventOut,
    status=201,
    roles=("analyst",),
    errors=(401, 403, 422),
)
def create_event(body: s.EventIn):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", action="event.create")
    event = DisasterEvent(org_id=org_id, created_by=p.profile_id, **body.model_dump())
    db.session.add(event)
    db.session.flush()
    record_audit(
        "event.created", "disaster_event", event.id, org_id=org_id, metadata={"event_type": body.event_type}
    )
    db.session.commit()
    return event_out(event)


@endpoint(
    bp,
    "/events/<uuid:event_id>",
    "GET",
    summary="Get a disaster event",
    tag="events",
    response=s.EventOut,
    errors=(401, 403, 404),
)
def get_event(event_id: uuid.UUID):
    p = current_principal()
    return event_out(get_in_org(DisasterEvent, event_id, resolve_org(p)))


@endpoint(
    bp,
    "/events/<uuid:event_id>",
    "PATCH",
    summary="Update event status or end date",
    tag="events",
    body=s.EventPatch,
    response=s.EventOut,
    roles=("analyst",),
    errors=(401, 403, 404, 422),
)
def update_event(event_id: uuid.UUID, body: s.EventPatch):
    p = current_principal()
    org_id = resolve_org(p)
    require_role(p, org_id, "analyst", action="event.update")
    event = get_in_org(DisasterEvent, event_id, org_id)
    changes = body.model_dump(exclude_unset=True)
    if "ended_on" in changes and changes["ended_on"] and changes["ended_on"] < event.started_on:
        raise ValidationFailed("ended_on must be on or after started_on")
    for k, v in changes.items():
        setattr(event, k, v)
    record_audit(
        "event.updated",
        "disaster_event",
        event.id,
        org_id=org_id,
        metadata={"fields_changed": sorted(changes)},
    )
    db.session.commit()
    return event_out(event)
