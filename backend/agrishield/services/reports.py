"""Evidence report generation: canonical JSON manifest + PDF rendered from it.

* The manifest is the reproducible source of truth for report content; its SHA-256 is printed in the
  PDF and stored in PostgreSQL alongside the PDF's SHA-256 (tamper/regeneration detection).
* PDFs are rendered with ReportLab in invariant mode (no embedded timestamps/random IDs), so the same
  manifest always yields identical bytes.
* All user-controlled text is XML-escaped before entering ReportLab Paragraph markup.
* Model findings and the human decision are presented in separate, labeled sections.
"""

from __future__ import annotations

import io
import json
import uuid
from datetime import UTC, datetime
from typing import Any
from xml.sax.saxutils import escape  # nosec B406 - escaping output text only; no XML is parsed

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import func, select

from ..auth.principal import Principal
from ..extensions import db
from ..models import (
    AgriculturalField,
    AssessmentReview,
    ClaimDiscrepancy,
    ClaimStatusHistory,
    DamageAssessment,
    DisasterEvent,
    Farmer,
    InsuranceClaim,
    Report,
    SatelliteAcquisition,
)
from ..storage import current_store, sha256_hex
from .artifacts import claim_prefix, store_artifact
from .assessments import DECISION_SUPPORT_NOTICE
from .audit import record_audit

TEMPLATE_VERSION = "evidence-report/1.2.0"


def _short(value: Any) -> str | None:
    return str(value)[:8] if value else None


def mask_ref(ref: str) -> str:
    return ("*" * max(len(ref) - 4, 0)) + ref[-4:] if len(ref) > 4 else "****"


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def build_manifest(
    claim: InsuranceClaim, report_version: int, generated_by: uuid.UUID, generated_at: datetime
) -> tuple[dict[str, Any], DamageAssessment | None, AssessmentReview | None]:
    field = db.session.get(AgriculturalField, claim.field_id)
    event = db.session.get(DisasterEvent, claim.event_id)
    farmer = db.session.get(Farmer, claim.farmer_id)
    assessment = db.session.execute(
        select(DamageAssessment)
        .where(DamageAssessment.claim_id == claim.id)
        .order_by(DamageAssessment.version.desc())
        .limit(1)
    ).scalar_one_or_none()
    reviews: list[AssessmentReview] = []
    acquisitions: list[SatelliteAcquisition] = []
    if assessment is not None:
        reviews = list(
            db.session.execute(
                select(AssessmentReview)
                .where(AssessmentReview.assessment_id == assessment.id)
                .order_by(AssessmentReview.review_version)
            ).scalars()
        )
        acquisitions = [
            db.session.get(SatelliteAcquisition, assessment.pre_acquisition_id),
            db.session.get(SatelliteAcquisition, assessment.post_acquisition_id),
        ]
    history = list(
        db.session.execute(
            select(ClaimStatusHistory)
            .where(ClaimStatusHistory.claim_id == claim.id)
            .order_by(ClaimStatusHistory.created_at)
        ).scalars()
    )
    discrepancies = list(
        db.session.execute(
            select(ClaimDiscrepancy)
            .where(ClaimDiscrepancy.claim_id == claim.id)
            .order_by(ClaimDiscrepancy.created_at)
        ).scalars()
    )
    latest = reviews[-1] if reviews else None

    manifest: dict[str, Any] = {
        "template_version": TEMPLATE_VERSION,
        "report_version": report_version,
        "generated_at": generated_at.isoformat(),
        "generated_by": _short(generated_by),
        "claim": {
            "id": str(claim.id),
            "claim_number": claim.claim_number,
            "version": claim.version,
            "status": claim.status,
            "loss_date": claim.loss_date.isoformat(),
            "farmer_reference_masked": mask_ref(farmer.external_ref) if farmer else None,
            "policy_reference_masked": mask_ref(claim.policy_reference) if claim.policy_reference else None,
            "claimed_affected_area_m2": float(claim.claimed_affected_area_m2)
            if claim.claimed_affected_area_m2 is not None
            else None,
            "claimed_severity": claim.claimed_severity,
        },
        "field": {
            "id": str(field.id),
            "name": field.name,
            "area_m2": float(field.area_m2),
            "area_method": field.area_method,
            "centroid": [float(field.centroid_lon), float(field.centroid_lat)],
        }
        if field
        else None,
        "event": {
            "id": str(event.id),
            "type": event.event_type,
            "name": event.name,
            "started_on": event.started_on.isoformat(),
            "ended_on": event.ended_on.isoformat() if event.ended_on else None,
        }
        if event
        else None,
        "model_findings": None,
        "human_review": [
            {
                "review_version": r.review_version,
                "reviewer": _short(r.reviewer_id),
                "action": r.action,
                "corrected_affected_area_m2": float(r.corrected_affected_area_m2)
                if r.corrected_affected_area_m2 is not None
                else None,
                "corrected_severity": r.corrected_severity,
                "notes": r.notes,
                "at": r.created_at.isoformat(),
            }
            for r in reviews
        ],
        "discrepancies": [
            {
                "category": d.category,
                "severity": d.severity,
                "status": d.status,
                "description": d.description,
                "resolution_note": d.resolution_note,
            }
            for d in discrepancies
        ],
        "claim_history": [
            {
                "from": h.from_status,
                "to": h.to_status,
                "action": h.action,
                "actor": _short(h.actor_id),
                "reason": h.reason,
                "at": h.created_at.isoformat(),
            }
            for h in history
        ],
        "human_decision": {
            "status": claim.status if claim.status in {"approved", "rejected"} else "pending",
            "decided_by": _short(claim.decided_by),
            "decided_at": claim.decided_at.isoformat() if claim.decided_at else None,
            "reason": claim.decision_reason,
        },
        "decision_support_notice": DECISION_SUPPORT_NOTICE,
    }
    if assessment is not None:
        manifest["model_findings"] = {
            "assessment_id": str(assessment.id),
            "assessment_version": assessment.version,
            "synthetic_data": assessment.synthetic_data,
            "method": assessment.method,
            "model": f"{assessment.model_name}@{assessment.model_version}",
            "dataset_version": assessment.dataset_version,
            "code_version": assessment.code_version,
            "field_area_m2": float(assessment.field_area_m2),
            "observed_area_m2": float(assessment.observed_area_m2),
            "affected_area_m2": float(assessment.affected_area_m2),
            "affected_area_interval_m2": [
                float(assessment.affected_area_low_m2),
                float(assessment.affected_area_high_m2),
            ],
            "affected_fraction": float(assessment.affected_fraction),
            "severity": assessment.severity,
            "confidence": float(assessment.confidence),
            "uncertainty": assessment.uncertainty,
            "limitations": assessment.limitations,
            "summary": assessment.summary,
            "area_method": (assessment.metrics.get("parameters") or {}).get("area_method"),
            "artifacts": assessment.metrics.get("artifacts", {}),
            "review_status": assessment.review_status,
            "random_forest_severity": _rf_summary(
                (assessment.metrics.get("parameters") or {}).get("rf_severity")
            ),
            "damage_zones": assessment.metrics.get("damage_zones"),
            "burn": assessment.metrics.get("burn"),
            "sar_flood": assessment.metrics.get("sar_flood"),
            "claim_verification": assessment.metrics.get("claim_verification"),
            "acquisitions": [
                {
                    "role": a.role,
                    "provider": a.provider,
                    "platform": a.platform,
                    "source_id": a.source_id,
                    "acquired_at": a.acquired_at.isoformat(),
                    "cloud_cover_pct": float(a.cloud_cover_pct) if a.cloud_cover_pct is not None else None,
                    "valid_coverage_pct": float(a.valid_coverage_pct),
                }
                for a in acquisitions
                if a is not None
            ],
        }
    return manifest, assessment, latest


def _rf_summary(rf: dict[str, Any] | None) -> dict[str, Any] | None:
    if not rf:
        return None
    keys = ("status", "model", "approval_status", "severity", "probabilities", "variant", "sensors")
    return {k: rf.get(k) for k in keys if k in rf}


# ---- PDF rendering -----------------------------------------------------------------------------
def _p(text: Any, style) -> Paragraph:
    return Paragraph(escape("" if text is None else str(text)).replace("\n", "<br/>"), style)


def render_pdf(manifest: dict[str, Any], manifest_sha256: str) -> bytes:
    styles = getSampleStyleSheet()
    body = styles["BodyText"]
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=10)
    h1, h2 = styles["Title"], styles["Heading2"]
    warn = ParagraphStyle(
        "warn", parent=body, textColor=colors.HexColor("#8a1c1c"), fontName="Helvetica-Bold"
    )
    buf = io.BytesIO()
    claim = manifest["claim"]
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Evidence report {claim['claim_number']}",
        author="AgriShield AI",
        subject="Crop damage evidence (decision support)",
        invariant=1,
    )
    story: list = [_p(f"Crop damage evidence report — {claim['claim_number']}", h1)]

    def table(rows: list[list[Any]], widths=(55 * mm, 115 * mm)) -> Table:
        t = Table([[_p(a, small), _p(b, small)] for a, b in rows], colWidths=list(widths))
        t.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f0f0f0")),
                ]
            )
        )
        return t

    story += [_p(manifest["decision_support_notice"], warn), Spacer(1, 4 * mm)]
    story += [
        _p("Claim and field", h2),
        table(
            [
                ["Claim number / version", f"{claim['claim_number']} / v{claim['version']}"],
                ["Claim status at generation", claim["status"]],
                ["Loss date", claim["loss_date"]],
                [
                    "Farmer's claimed loss",
                    (
                        f"{claim['claimed_affected_area_m2'] / 10000:.2f} ha"
                        if claim.get("claimed_affected_area_m2") is not None
                        else "area not stated"
                    )
                    + f"; level: {claim.get('claimed_severity') or 'not stated'}",
                ],
                ["Farmer reference (masked)", claim["farmer_reference_masked"]],
                [
                    "Field",
                    f"{manifest['field']['name']} ({manifest['field']['id']})" if manifest["field"] else "—",
                ],
                [
                    "Field area",
                    f"{manifest['field']['area_m2'] / 10000:.2f} ha ({manifest['field']['area_method']})"
                    if manifest["field"]
                    else "—",
                ],
                [
                    "Event",
                    f"{manifest['event']['type']}: {manifest['event']['name']} "
                    f"({manifest['event']['started_on']} – {manifest['event']['ended_on'] or 'ongoing'})"
                    if manifest["event"]
                    else "—",
                ],
            ]
        ),
    ]

    mf = manifest["model_findings"]
    story += [Spacer(1, 4 * mm), _p("Section A — Model findings (decision support, not a decision)", h2)]
    if mf is None:
        story.append(_p("No damage assessment has been produced for this claim.", body))
    else:
        if mf["synthetic_data"]:
            story.append(
                _p(
                    "SYNTHETIC TEST DATA — these findings were produced from locally generated imagery "
                    "and must not be used as evidence.",
                    warn,
                )
            )
        lo, hi = mf["affected_area_interval_m2"]
        story.append(
            table(
                [
                    ["Assessment id / version", f"{mf['assessment_id']} / v{mf['assessment_version']}"],
                    ["Method / model", f"{mf['method']} / {mf['model']}"],
                    ["Dataset / code version", f"{mf['dataset_version']} / {mf['code_version']}"],
                    [
                        "Affected area (point estimate)",
                        f"{mf['affected_area_m2'] / 10000:.2f} ha ({mf['affected_fraction']:.1%} of field)",
                    ],
                    ["Plausible range", f"{lo / 10000:.2f} – {hi / 10000:.2f} ha"],
                    ["Uncertainty method", mf["uncertainty"].get("interval_method")],
                    ["Observed (cloud-free) area", f"{mf['observed_area_m2'] / 10000:.2f} ha"],
                    [
                        "Severity band / confidence",
                        f"{mf['severity']} / {mf['confidence']:.2f} "
                        f"({mf['uncertainty'].get('confidence_kind')})",
                    ],
                    ["Area methodology", mf["area_method"]],
                    ["Human review status", mf["review_status"]],
                ]
            )
        )
        extra = []
        rf = mf.get("random_forest_severity")
        if rf and rf.get("status") == "ok":
            probs = ", ".join(f"{k} {v:.0%}" for k, v in (rf.get("probabilities") or {}).items() if v)
            extra.append(
                [
                    "Random Forest severity",
                    f"{rf['severity']} ({probs}); {rf.get('sensors')}; {rf.get('model')}, "
                    f"approval: {rf.get('approval_status')}",
                ]
            )
        zones = mf.get("damage_zones")
        if zones:
            extra.append(
                [
                    "Damage zones (OpenCV)",
                    f"{zones['zone_count']} zone(s); largest {zones['largest_zone_m2'] / 10000:.2f} ha",
                ]
            )
        burn = mf.get("burn") or {}
        if burn.get("status") == "ok":
            extra.append(
                [
                    "Burn index (dNBR)",
                    f"{burn['burnt_area_m2'] / 10000:.2f} ha burnt: {burn['burnt_standing_crop_m2'] / 10000:.2f} ha "
                    f"standing crop, {burn['burnt_residue_m2'] / 10000:.2f} ha residue after harvest "
                    f"(threshold {burn['dnbr_threshold']})",
                ]
            )
        flood = mf.get("sar_flood") or {}
        if flood.get("status") == "ok":
            extra.append(
                [
                    "Flood water (Sentinel-1)",
                    f"{flood['flooded_area_m2'] / 10000:.2f} ha: {flood['flooded_standing_crop_m2'] / 10000:.2f} ha "
                    f"standing crop, {flood['flooded_other_m2'] / 10000:.2f} ha other ground",
                ]
            )
        if extra:
            story += [Spacer(1, 2 * mm), table(extra)]
        cv = mf.get("claim_verification")
        if cv:
            story += [Spacer(1, 2 * mm), _p("Automatic claim verification", styles["Heading3"])]
            story.append(
                table(
                    [
                        [
                            "Verdict / risk score",
                            f"{cv['verdict'].replace('_', ' ')} / {cv['risk_score']} of 100",
                        ],
                        ["Recommendation", cv["recommendation"]],
                    ]
                )
            )
            story += [_p(f"• [{f['severity']}] {f['message']}", small) for f in cv.get("findings", [])]
            story.append(_p(cv.get("notice", ""), small))
        story += [Spacer(1, 2 * mm), _p("Imagery and provenance", styles["Heading3"])]
        story.append(
            table(
                [
                    [
                        f"{a['role']} scene",
                        f"{a['platform']} {a['source_id']} acquired {a['acquired_at']}; "
                        f"scene cloud {a['cloud_cover_pct']}%, valid field coverage "
                        f"{a['valid_coverage_pct']}% ({a['provider']})",
                    ]
                    for a in mf["acquisitions"]
                ]
            )
        )
        story += [Spacer(1, 2 * mm), _p("Limitations", styles["Heading3"])]
        story += [_p(f"• {item}", small) for item in mf["limitations"]]

    story += [Spacer(1, 4 * mm), _p("Section B — Human review", h2)]
    if manifest["human_review"]:
        story.append(
            table(
                [
                    [
                        f"Review v{r['review_version']} ({r['at']})",
                        f"{r['action']} by reviewer {r['reviewer']}"
                        + (
                            f"; corrected area {r['corrected_affected_area_m2'] / 10000:.2f} ha, severity "
                            f"{r['corrected_severity']}"
                            if r["corrected_affected_area_m2"] is not None
                            else ""
                        )
                        + f". Notes: {r['notes']}",
                    ]
                    for r in manifest["human_review"]
                ]
            )
        )
    else:
        story.append(_p("No human review of model findings has been recorded.", body))
    if manifest["discrepancies"]:
        story += [Spacer(1, 2 * mm), _p("Discrepancies", styles["Heading3"])]
        story.append(
            table(
                [
                    [
                        f"{d['category']} ({d['severity']}, {d['status']})",
                        d["description"]
                        + (f" — Resolution: {d['resolution_note']}" if d["resolution_note"] else ""),
                    ]
                    for d in manifest["discrepancies"]
                ]
            )
        )

    decision = manifest["human_decision"]
    story += [
        Spacer(1, 4 * mm),
        _p("Section C — Human claim decision", h2),
        table(
            [
                ["Decision", decision["status"]],
                ["Decided by / at", f"{decision['decided_by'] or '—'} / {decision['decided_at'] or '—'}"],
                ["Reason", decision["reason"] or "—"],
            ]
        ),
    ]
    story += [
        Spacer(1, 2 * mm),
        _p("Claim history", styles["Heading3"]),
        table(
            [
                [
                    h["at"],
                    f"{h['action']}: {h['from'] or '—'} → {h['to']} by {h['actor']}"
                    + (f". Reason: {h['reason']}" if h["reason"] else ""),
                ]
                for h in manifest["claim_history"]
            ]
        ),
    ]
    story += [
        Spacer(1, 4 * mm),
        _p(
            f"Report v{manifest['report_version']} generated {manifest['generated_at']} by {manifest['generated_by']} "
            f"using {manifest['template_version']}. Manifest SHA-256: {manifest_sha256}. Verify integrity with "
            "GET /api/v1/reports/{id}/verify.",
            small,
        ),
    ]
    doc.build(story)
    return buf.getvalue()


def generate_report(principal: Principal, org_id: uuid.UUID, claim: InsuranceClaim) -> Report:
    version = (
        db.session.scalar(select(func.max(Report.report_version)).where(Report.claim_id == claim.id)) or 0
    ) + 1
    generated_at = datetime.now(UTC).replace(microsecond=0)
    manifest, assessment, review = build_manifest(claim, version, principal.profile_id, generated_at)
    manifest_bytes = canonical_json(manifest)
    manifest_sha = sha256_hex(manifest_bytes)
    pdf = render_pdf(manifest, manifest_sha)
    report_id = uuid.uuid4()
    prefix = f"{claim_prefix(org_id, claim.id)}/reports/v{version}-{report_id.hex[:12]}"
    prov = {"template_version": TEMPLATE_VERSION, "report_version": version}
    manifest_art = store_artifact(
        org_id=org_id,
        kind="report_manifest",
        key=f"{prefix}.json",
        data=manifest_bytes,
        media_type="application/json",
        claim_id=claim.id,
        field_id=claim.field_id,
        provenance=prov,
        created_by=principal.profile_id,
    )
    pdf_art = store_artifact(
        org_id=org_id,
        kind="report_pdf",
        key=f"{prefix}.pdf",
        data=pdf,
        media_type="application/pdf",
        claim_id=claim.id,
        field_id=claim.field_id,
        provenance=prov,
        created_by=principal.profile_id,
    )
    report = Report(
        id=report_id,
        org_id=org_id,
        claim_id=claim.id,
        report_version=version,
        assessment_id=assessment.id if assessment else None,
        assessment_version=assessment.version if assessment else None,
        review_id=review.id if review else None,
        claim_version=claim.version,
        pdf_artifact_id=pdf_art.id,
        manifest_artifact_id=manifest_art.id,
        manifest_sha256=manifest_sha,
        pdf_sha256=pdf_art.sha256,
        template_version=TEMPLATE_VERSION,
        generated_by=principal.profile_id,
        generated_at=generated_at,
    )
    db.session.add(report)
    db.session.flush()
    record_audit(
        "report.generated",
        "report",
        report.id,
        org_id=org_id,
        metadata={
            "report_version": version,
            "sha256": pdf_art.sha256,
            "assessment_version": report.assessment_version,
        },
    )
    return report


def verify_report(report: Report) -> dict[str, Any]:
    from ..models import Artifact

    store = current_store()
    pdf_art = db.session.get(Artifact, report.pdf_artifact_id)
    man_art = db.session.get(Artifact, report.manifest_artifact_id)

    def matches(art, expected: str) -> bool:
        try:
            return art is not None and sha256_hex(store.get(art.object_key)) == expected == art.sha256
        except Exception:  # noqa: BLE001 - missing/unreadable object counts as a mismatch
            return False

    claim = db.session.get(InsuranceClaim, report.claim_id)
    latest_assessment = db.session.execute(
        select(DamageAssessment.id)
        .where(DamageAssessment.claim_id == report.claim_id)
        .order_by(DamageAssessment.version.desc())
        .limit(1)
    ).scalar_one_or_none()
    latest_review = None
    if latest_assessment is not None:
        latest_review = db.session.execute(
            select(AssessmentReview.id)
            .where(AssessmentReview.assessment_id == latest_assessment)
            .order_by(AssessmentReview.review_version.desc())
            .limit(1)
        ).scalar_one_or_none()
    current = (
        claim is not None
        and claim.version == report.claim_version
        and latest_assessment == report.assessment_id
        and latest_review == report.review_id
    )
    return {
        "report_id": report.id,
        "pdf_matches": matches(pdf_art, report.pdf_sha256),
        "manifest_matches": matches(man_art, report.manifest_sha256),
        "source_versions_current": current,
        "verified_at": datetime.now(UTC),
    }
