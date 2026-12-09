from __future__ import annotations

from typing import Any

from sqlalchemy import Select, func, select

from ..auth.principal import Principal
from ..extensions import db
from ..models import (
    AgriculturalField,
    Artifact,
    DamageAssessment,
    DisasterEvent,
    Farmer,
    InsuranceClaim,
    SatelliteAcquisition,
)
from ..services.assessments import DECISION_SUPPORT_NOTICE, latest_review
from ..services.claims import allowed_actions
from . import schemas as s


def paginate(stmt: Select, query: s.PageQuery) -> tuple[list[Any], int]:
    total = db.session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = db.session.execute(stmt.limit(query.page_size).offset((query.page - 1) * query.page_size)).all()
    return rows, total


def farmer_out(f: Farmer) -> s.FarmerOut:
    return s.FarmerOut(
        id=f.id,
        external_ref=f.external_ref,
        display_name=f.display_name,
        profile_linked=f.profile_id is not None,
        consent_recorded=f.consent_recorded_at is not None,
        created_at=f.created_at,
    )


def field_out(f: AgriculturalField) -> s.FieldOut:
    return s.FieldOut(
        id=f.id,
        farmer_id=f.farmer_id,
        name=f.name,
        boundary=f.boundary_geojson,
        area_m2=float(f.area_m2),
        area_method=f.area_method,
        bbox=[float(v) for v in f.bbox],
        centroid=[float(f.centroid_lon), float(f.centroid_lat)],
        validation_status=f.validation_status,
        validation_notes=list(f.validation_notes or []),
        created_at=f.created_at,
        updated_at=f.updated_at,
    )


def event_out(e: DisasterEvent) -> s.EventOut:
    return s.EventOut.model_validate(e)


CLAIM_COLUMNS = (
    InsuranceClaim,
    Farmer.external_ref,
    Farmer.profile_id,
    AgriculturalField.name,
    DisasterEvent.name,
)


def claim_select() -> Select:
    return (
        select(*CLAIM_COLUMNS)
        .join(Farmer, Farmer.id == InsuranceClaim.farmer_id)
        .join(AgriculturalField, AgriculturalField.id == InsuranceClaim.field_id)
        .join(DisasterEvent, DisasterEvent.id == InsuranceClaim.event_id)
    )


def claim_out_row(row, principal: Principal) -> s.ClaimOut:
    c, ext_ref, farmer_profile, field_name, event_name = row
    owned = farmer_profile == principal.profile_id and principal.has_role(c.org_id, "farmer")
    return s.ClaimOut(
        id=c.id,
        claim_number=c.claim_number,
        status=c.status,
        version=c.version,
        farmer_id=c.farmer_id,
        farmer_external_ref=ext_ref,
        field_id=c.field_id,
        field_name=field_name,
        event_id=c.event_id,
        event_name=event_name,
        loss_date=c.loss_date,
        policy_reference=c.policy_reference,
        description=c.description,
        claimed_affected_area_ha=(
            round(float(c.claimed_affected_area_m2) / 10_000, 4)
            if c.claimed_affected_area_m2 is not None
            else None
        ),
        claimed_severity=c.claimed_severity,
        submitted_at=c.submitted_at,
        decided_at=c.decided_at,
        decided_by=c.decided_by,
        decision_reason=c.decision_reason,
        created_at=c.created_at,
        updated_at=c.updated_at,
        allowed_actions=allowed_actions(principal, c, owned=owned),
    )


def claim_out(claim: InsuranceClaim, principal: Principal) -> s.ClaimOut:
    row = db.session.execute(claim_select().where(InsuranceClaim.id == claim.id)).one()
    return claim_out_row(row, principal)


def acquisition_out(a: SatelliteAcquisition) -> s.AcquisitionOut:
    return s.AcquisitionOut(
        id=a.id,
        role=a.role,
        provider=a.provider,
        platform=a.platform,
        source_id=a.source_id,
        acquired_at=a.acquired_at,
        processing_baseline=a.processing_baseline,
        cloud_cover_pct=float(a.cloud_cover_pct) if a.cloud_cover_pct is not None else None,
        valid_coverage_pct=float(a.valid_coverage_pct),
        footprint_bbox=[float(v) for v in a.footprint_bbox],
        quality_flags=a.quality_flags,
        provenance=a.provenance,
    )


def assessment_out(a: DamageAssessment) -> s.AssessmentOut:
    pre = db.session.get(SatelliteAcquisition, a.pre_acquisition_id)
    post = db.session.get(SatelliteAcquisition, a.post_acquisition_id)
    previews = db.session.execute(
        select(Artifact)
        .where(
            Artifact.source_job_id == a.job_id,
            Artifact.kind == "preview",
            Artifact.retention_state != "deleted",
        )
        .order_by(Artifact.object_key)
    ).scalars()
    layers = [
        s.LayerOut(
            artifact_id=p.id,
            name=p.provenance.get("name", "layer"),
            description=p.provenance.get("description", ""),
            bounds=p.provenance.get("bounds_wgs84", []),
        )
        for p in previews
        if p.provenance.get("bounds_wgs84")
    ]
    review = latest_review(a.id)
    metrics = {k: v for k, v in (a.metrics or {}).items() if k != "artifacts"}
    zones = ((a.metrics or {}).get("artifacts") or {}).get("damage_zones.geojson") or {}
    return s.AssessmentOut(
        id=a.id,
        claim_id=a.claim_id,
        field_id=a.field_id,
        job_id=a.job_id,
        version=a.version,
        method=a.method,
        model_name=a.model_name,
        model_version=a.model_version,
        dataset_version=a.dataset_version,
        code_version=a.code_version,
        pre_acquisition=acquisition_out(pre),
        post_acquisition=acquisition_out(post),
        field_area_m2=float(a.field_area_m2),
        observed_area_m2=float(a.observed_area_m2),
        affected_area_m2=float(a.affected_area_m2),
        affected_area_low_m2=float(a.affected_area_low_m2),
        affected_area_high_m2=float(a.affected_area_high_m2),
        affected_fraction=float(a.affected_fraction),
        severity=a.severity,
        confidence=float(a.confidence),
        uncertainty=a.uncertainty,
        limitations=list(a.limitations),
        metrics=metrics,
        summary=a.summary,
        synthetic_data=a.synthetic_data,
        review_status=a.review_status,
        latest_review=s.ReviewOut.model_validate(review) if review else None,
        layers=layers,
        damage_zones_artifact_id=zones.get("id"),
        created_at=a.created_at,
        decision_support_notice=DECISION_SUPPORT_NOTICE,
    )
