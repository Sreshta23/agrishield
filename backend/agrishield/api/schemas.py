"""Pydantic request/response contracts for API v1."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import Annotated, Any, Generic, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

T = TypeVar("T")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _no_control_chars(value: str) -> str:
    if _CONTROL.search(value):
        raise ValueError("must not contain control characters")
    return value


def Text(max_length: int, min_length: int = 1):
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=min_length, max_length=max_length),
        AfterValidator(_no_control_chars),
    ]


RoleCode = Literal["farmer", "analyst", "reviewer", "admin"]
ClaimStatus = Literal["draft", "submitted", "under_review", "returned", "approved", "rejected", "withdrawn"]
Severity = Literal["none", "low", "moderate", "high", "severe"]
EventType = Literal["flood", "drought", "hail", "storm", "cyclone", "pest", "fire", "frost", "other"]
DiscrepancyCategory = Literal[
    "boundary_mismatch",
    "date_mismatch",
    "coverage_gap",
    "severity_mismatch",
    "area_mismatch",
    "data_quality",
    "other",
]
ExternalRef = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
]


class InModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OutModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PageQuery(InModel):
    page: int = Field(1, ge=1, le=10_000)
    page_size: int = Field(25, ge=1, le=100)


class Page(BaseModel, Generic[T]):
    items: list[T]
    page: int
    page_size: int
    total: int


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str | None = None
    details: Any | None = None


class ErrorEnvelope(BaseModel):
    error: ErrorBody


# ---- health / auth / me ----------------------------------------------------------------------
class HealthOut(BaseModel):
    status: Literal["ok"]


class ReadyOut(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, str]


class AuthConfigOut(BaseModel):
    dev_login_enabled: bool
    oidc_issuer_configured: bool


class DevUserOut(BaseModel):
    profile_id: uuid.UUID
    display_name: str | None
    status: str
    roles: list[str]


class DevUsersOut(BaseModel):
    items: list[DevUserOut]


class DevLoginIn(InModel):
    profile_id: uuid.UUID


class TokenOut(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - token type label, not a secret
    expires_in: int


class MembershipOut(BaseModel):
    org_id: uuid.UUID
    org_name: str
    org_slug: str
    roles: list[RoleCode]


class MeOut(BaseModel):
    id: uuid.UUID
    display_name: str | None
    status: str
    memberships: list[MembershipOut]


class ProfileDisplayNameIn(InModel):
    display_name: Text(120)


# ---- admin -----------------------------------------------------------------------------------
class ProfileQuery(PageQuery):
    status: Literal["pending", "active", "disabled"] | None = None


class AdminProfileOut(BaseModel):
    id: uuid.UUID
    display_name: str | None
    status: str
    roles: list[RoleCode]
    created_at: datetime


class RoleGrantIn(InModel):
    role: RoleCode


# ---- access requests (self sign-up) ---------------------------------------------------------------
AccessRole = Literal["farmer", "analyst", "reviewer"]


class AccessRequestIn(InModel):
    role: AccessRole
    message: Text(1000) | None = None


class AccessApproveIn(InModel):
    note: Text(2000) | None = None


class AccessRejectIn(InModel):
    note: Text(2000)


class AccessRequestQuery(PageQuery):
    status: Literal["pending", "approved", "rejected"] | None = "pending"


class AccessRequestOut(OutModel):
    id: uuid.UUID
    profile_id: uuid.UUID
    org_id: uuid.UUID
    requested_role: AccessRole
    full_name: str | None
    contact_email: str | None
    message: str | None
    status: Literal["pending", "approved", "rejected"]
    decision_note: str | None
    decided_at: datetime | None
    created_at: datetime


class MyAccessRequestOut(BaseModel):
    signup_open: bool
    org_name: str | None
    request: AccessRequestOut | None


class ProfileStatusIn(InModel):
    status: Literal["active", "disabled"]


# ---- farmers ---------------------------------------------------------------------------------
class FarmerIn(InModel):
    external_ref: ExternalRef
    display_name: Text(120) | None = None
    profile_id: uuid.UUID | None = None
    consent_reference: Text(120) | None = None


class FarmerOut(OutModel):
    id: uuid.UUID
    external_ref: str
    display_name: str | None
    profile_linked: bool
    consent_recorded: bool
    created_at: datetime


class FarmerQuery(PageQuery):
    q: Annotated[str, StringConstraints(max_length=64)] | None = None


# ---- fields ----------------------------------------------------------------------------------
class GeometryIn(InModel):
    boundary: dict[str, Any]


class BoundaryCandidateOut(BaseModel):
    index: int
    valid: bool
    errors: list[str] = []
    boundary: dict[str, Any]
    properties: dict[str, str] = {}
    area_m2: float | None = None
    area_ha: float | None = None
    centroid: list[float] | None = None
    notes: list[str] = []


class BoundaryImportOut(BaseModel):
    source_format: str
    source_crs: str
    feature_count: int
    polygon_count: int
    truncated: bool
    reader: str
    candidates: list[BoundaryCandidateOut]


class GeometryCheckOut(BaseModel):
    valid: bool
    area_m2: float | None = None
    area_ha: float | None = None
    area_method: str | None = None
    bbox: list[float] | None = None
    centroid: list[float] | None = None
    notes: list[str] = []
    errors: list[str] = []


class FieldIn(InModel):
    farmer_id: uuid.UUID
    name: Text(120)
    boundary: dict[str, Any]


class FieldPatch(InModel):
    name: Text(120) | None = None
    boundary: dict[str, Any] | None = None


class FieldOut(OutModel):
    id: uuid.UUID
    farmer_id: uuid.UUID
    name: str
    boundary: dict[str, Any]
    area_m2: float
    area_method: str
    bbox: list[float]
    centroid: list[float]
    validation_status: str
    validation_notes: list[str]
    created_at: datetime
    updated_at: datetime


class FieldQuery(PageQuery):
    farmer_id: uuid.UUID | None = None


# ---- events ----------------------------------------------------------------------------------
class EventIn(InModel):
    event_type: EventType
    name: Text(160)
    started_on: date
    ended_on: date | None = None
    region_description: Text(240) | None = None
    source: Text(160) | None = None

    @model_validator(mode="after")
    def _dates(self):
        if self.ended_on and self.ended_on < self.started_on:
            raise ValueError("ended_on must be on or after started_on")
        return self


class EventPatch(InModel):
    status: Literal["reported", "verified", "closed"] | None = None
    ended_on: date | None = None


class EventOut(OutModel):
    id: uuid.UUID
    event_type: str
    name: str
    started_on: date
    ended_on: date | None
    region_description: str | None
    source: str | None
    status: str
    created_at: datetime


class EventQuery(PageQuery):
    event_type: EventType | None = None
    status: Literal["reported", "verified", "closed"] | None = None


# ---- claims ----------------------------------------------------------------------------------
ClaimedSeverity = Literal["low", "moderate", "high", "severe"]
ClaimedAreaHa = Annotated[
    float, Field(ge=0, le=10_000, description="Damaged area the farmer reports, in hectares")
]


class ClaimIn(InModel):
    field_id: uuid.UUID
    event_id: uuid.UUID
    loss_date: date
    policy_reference: ExternalRef | None = None
    description: Text(4000) | None = None
    claimed_affected_area_ha: ClaimedAreaHa | None = None
    claimed_severity: ClaimedSeverity | None = None


class ClaimPatch(InModel):
    expected_version: int = Field(ge=1)
    event_id: uuid.UUID | None = None
    loss_date: date | None = None
    policy_reference: ExternalRef | None = None
    description: Text(4000) | None = None
    claimed_affected_area_ha: ClaimedAreaHa | None = None
    claimed_severity: ClaimedSeverity | None = None


class ClaimOut(BaseModel):
    id: uuid.UUID
    claim_number: str
    status: ClaimStatus
    version: int
    farmer_id: uuid.UUID
    farmer_external_ref: str
    field_id: uuid.UUID
    field_name: str
    event_id: uuid.UUID
    event_name: str
    loss_date: date
    policy_reference: str | None
    description: str | None
    claimed_affected_area_ha: float | None = None
    claimed_severity: str | None = None
    submitted_at: datetime | None
    decided_at: datetime | None
    decided_by: uuid.UUID | None
    decision_reason: str | None
    created_at: datetime
    updated_at: datetime
    allowed_actions: list[str]


class ClaimQuery(PageQuery):
    status: ClaimStatus | None = None
    field_id: uuid.UUID | None = None
    farmer_id: uuid.UUID | None = None


ClaimAction = Literal["submit", "withdraw", "start_review", "return", "approve", "reject"]


class TransitionIn(InModel):
    action: ClaimAction
    expected_version: int = Field(ge=1)
    reason: Text(2000) | None = None


class HistoryOut(OutModel):
    id: uuid.UUID
    from_status: str | None
    to_status: str
    action: str
    actor_id: uuid.UUID
    reason: str | None
    created_at: datetime


class HistoryList(BaseModel):
    items: list[HistoryOut]


# ---- processing jobs -------------------------------------------------------------------------
class DateWindow(InModel):
    start: date
    end: date

    @model_validator(mode="after")
    def _ordered(self):
        if self.end < self.start:
            raise ValueError("end must be on or after start")
        if (self.end - self.start).days > 120:
            raise ValueError("window must be at most 120 days")
        return self


FixtureScenario = Literal[
    "damage", "no_damage", "no_imagery", "cloudy", "partial", "transient_error", "crs_mismatch"
]


class AssessmentJobIn(InModel):
    pre_window: DateWindow
    post_window: DateWindow
    max_cloud_pct: float = Field(40, ge=0, le=100)
    sensor: Literal["sentinel-2"] = "sentinel-2"
    fixture_scenario: FixtureScenario | None = Field(
        None, description="Only honored by the synthetic fixture provider (dev/test)."
    )

    @model_validator(mode="after")
    def _windows(self):
        if self.pre_window.end >= self.post_window.start:
            raise ValueError("pre_window must end before post_window starts")
        return self


class JobOut(OutModel):
    id: uuid.UUID
    job_type: str
    status: str
    claim_id: uuid.UUID | None
    field_id: uuid.UUID
    attempts: int
    max_attempts: int
    progress_stage: str | None
    error_code: str | None
    error_message: str | None
    run_after: datetime
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class JobQuery(PageQuery):
    claim_id: uuid.UUID | None = None
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"] | None = None


# ---- assessments -----------------------------------------------------------------------------
class AcquisitionOut(OutModel):
    id: uuid.UUID
    role: str
    provider: str
    platform: str
    source_id: str
    acquired_at: datetime
    processing_baseline: str | None
    cloud_cover_pct: float | None
    valid_coverage_pct: float
    footprint_bbox: list[float]
    quality_flags: dict[str, Any]
    provenance: dict[str, Any]


class LayerOut(BaseModel):
    artifact_id: uuid.UUID
    name: str
    description: str
    bounds: list[list[float]]  # [[south, west], [north, east]] in WGS84


class ReviewIn(InModel):
    action: Literal["accept", "correct", "reject_evidence"]
    notes: Text(4000)
    corrected_affected_area_m2: float | None = Field(None, ge=0)
    corrected_severity: Severity | None = None

    @model_validator(mode="after")
    def _correction(self):
        if self.action == "correct":
            if self.corrected_affected_area_m2 is None or self.corrected_severity is None:
                raise ValueError("corrections require corrected_affected_area_m2 and corrected_severity")
        elif self.corrected_affected_area_m2 is not None or self.corrected_severity is not None:
            raise ValueError("corrected values are only allowed with action 'correct'")
        return self


class ReviewOut(OutModel):
    id: uuid.UUID
    assessment_id: uuid.UUID
    review_version: int
    reviewer_id: uuid.UUID
    action: str
    corrected_affected_area_m2: float | None
    corrected_severity: str | None
    notes: str
    created_at: datetime


class ReviewList(BaseModel):
    items: list[ReviewOut]


class AssessmentOut(BaseModel):
    id: uuid.UUID
    claim_id: uuid.UUID
    field_id: uuid.UUID
    job_id: uuid.UUID
    version: int
    method: str
    model_name: str
    model_version: str
    dataset_version: str
    code_version: str
    pre_acquisition: AcquisitionOut
    post_acquisition: AcquisitionOut
    field_area_m2: float
    observed_area_m2: float
    affected_area_m2: float
    affected_area_low_m2: float
    affected_area_high_m2: float
    affected_fraction: float
    severity: Severity
    confidence: float
    uncertainty: dict[str, Any]
    limitations: list[str]
    metrics: dict[str, Any]
    summary: str
    synthetic_data: bool
    review_status: str
    latest_review: ReviewOut | None
    layers: list[LayerOut]
    damage_zones_artifact_id: uuid.UUID | None = Field(
        None, description="GeoJSON artifact with the OpenCV damage-zone outlines (WGS84), if produced."
    )
    created_at: datetime
    decision_support_notice: str


class AssessmentList(BaseModel):
    items: list[AssessmentOut]


# ---- discrepancies ---------------------------------------------------------------------------
class DiscrepancyIn(InModel):
    category: DiscrepancyCategory
    severity: Literal["low", "medium", "high"]
    description: Text(4000)
    assessment_id: uuid.UUID | None = None


class DiscrepancyResolveIn(InModel):
    status: Literal["resolved", "dismissed"]
    resolution_note: Text(4000)


class DiscrepancyOut(OutModel):
    id: uuid.UUID
    claim_id: uuid.UUID
    assessment_id: uuid.UUID | None
    category: str
    severity: str
    description: str
    status: str
    resolution_note: str | None
    resolved_by: uuid.UUID | None
    resolved_at: datetime | None
    created_by: uuid.UUID
    created_at: datetime


class DiscrepancyList(BaseModel):
    items: list[DiscrepancyOut]


# ---- artifacts & reports ---------------------------------------------------------------------
class ArtifactOut(OutModel):
    id: uuid.UUID
    kind: str
    media_type: str
    size_bytes: int
    sha256: str
    original_filename: str | None
    source_job_id: uuid.UUID | None
    retention_state: str
    created_at: datetime


class ArtifactList(BaseModel):
    items: list[ArtifactOut]


class SignedUrlOut(BaseModel):
    url: str
    expires_at: datetime


class ReportOut(OutModel):
    id: uuid.UUID
    claim_id: uuid.UUID
    report_version: int
    assessment_id: uuid.UUID | None
    assessment_version: int | None
    review_id: uuid.UUID | None
    claim_version: int
    pdf_sha256: str
    manifest_sha256: str
    template_version: str
    generated_by: uuid.UUID
    generated_at: datetime


class ReportList(BaseModel):
    items: list[ReportOut]


class ReportVerifyOut(BaseModel):
    report_id: uuid.UUID
    pdf_matches: bool
    manifest_matches: bool
    source_versions_current: bool
    verified_at: datetime


# ---- audit / ops -----------------------------------------------------------------------------
class AuditQuery(PageQuery):
    action: Annotated[str, StringConstraints(max_length=64)] | None = None
    target_type: Annotated[str, StringConstraints(max_length=48)] | None = None
    target_id: Annotated[str, StringConstraints(max_length=64)] | None = None
    actor_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None


class AuditOut(OutModel):
    id: int
    actor_id: uuid.UUID | None
    actor_type: str
    action: str
    target_type: str
    target_id: str | None
    outcome: str
    correlation_id: str | None
    metadata: dict[str, Any]
    occurred_at: datetime


class JobHealthOut(BaseModel):
    counts_by_status: dict[str, int]
    oldest_queued_age_seconds: float | None
    retrying: int
    stale_leases: int
    succeeded_last_24h: int
    failed_last_24h: int
    failures_by_code_24h: dict[str, int]
