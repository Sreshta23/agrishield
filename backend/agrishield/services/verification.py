"""Automatic claim verification: compare what the farmer claimed with the satellite assessment.

The check is deterministic and explainable. Each rule produces a finding with a category (the same
categories reviewers use for discrepancies), a weight and a plain-language reason. Findings add up to a
0-100 risk score and a verdict:

- ``consistent``: nothing material found;
- ``minor_inconsistency``: verify the flagged items before deciding;
- ``major_inconsistency``: possible over-claim or misreported loss; inspect the field before deciding;
- ``inconclusive``: the imagery is too limited (cloud, synthetic data) to judge the claim.

It is decision support only. It never changes the claim's status: a reviewer decides, and may record a
formal discrepancy from any finding.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from ..ml.severity import SEVERITY_CLASSES

VERSION = "claim-verification/1.2.0"
AREA_TOLERANCE = 0.10  # claimed area may exceed the satellite upper bound by 10 % before it is flagged
MAJOR_OVERCLAIM = 0.50  # > 50 % above the upper bound is a major finding
LOW_OBSERVED_FRACTION = 0.7
FLOOD_EVENTS = ("flood", "cyclone", "storm")
MIN_BURN_M2 = 10_000.0  # 1 ha: smallest burnt area that changes a finding (fire claims only)


@dataclass(frozen=True)
class AssessmentFacts:
    field_area_m2: float
    affected_area_m2: float
    affected_low_m2: float
    affected_high_m2: float
    severity: str
    observed_fraction: float
    pre_acquired: date
    post_acquired: date
    synthetic: bool
    rf_severity: str | None = None
    burnt_standing_crop_m2: float | None = None  # dNBR burn layer, when the provider supplies B12
    burnt_residue_m2: float | None = None
    event_type: str | None = None  # the claim's disaster type (flood, fire, ...)
    flooded_standing_crop_m2: float | None = None  # Sentinel-1 flood layer, when SAR is available
    flooded_other_m2: float | None = None


def ha(m2: float) -> float:
    return round(m2 / 10_000, 2)


def _finding(code, category, weight, message, **evidence) -> dict[str, Any]:
    level = "high" if weight >= 30 else "medium" if weight >= 15 else "low"
    return {
        "code": code,
        "category": category,
        "severity": level,
        "weight": weight,
        "message": message,
        "evidence": evidence,
    }


def verify_claim(
    claimed_area_m2: float | None,
    claimed_severity: str | None,
    loss_date: date,
    facts: AssessmentFacts,
) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []

    if claimed_area_m2 is None and claimed_severity is None:
        findings.append(
            _finding(
                "claim_figures_missing",
                "other",
                0,
                "The claim states no damaged area or damage level, so it can only be checked for timing.",
            )
        )

    if claimed_area_m2 is not None:
        if claimed_area_m2 > facts.field_area_m2 * (1 + AREA_TOLERANCE):
            findings.append(
                _finding(
                    "claimed_area_exceeds_field",
                    "area_mismatch",
                    45,
                    f"Claimed damaged area ({ha(claimed_area_m2)} ha) is larger than the whole registered "
                    f"field ({ha(facts.field_area_m2)} ha).",
                    claimed_ha=ha(claimed_area_m2),
                    field_ha=ha(facts.field_area_m2),
                )
            )
        elif claimed_area_m2 > facts.affected_high_m2 * (1 + AREA_TOLERANCE):
            excess = (claimed_area_m2 - facts.affected_high_m2) / max(facts.affected_high_m2, 1.0)
            major = excess > MAJOR_OVERCLAIM
            findings.append(
                _finding(
                    "claimed_area_above_satellite_range",
                    "area_mismatch",
                    35 if major else 20,
                    f"Claimed damaged area ({ha(claimed_area_m2)} ha) is above the satellite estimate's upper "
                    f"bound ({ha(facts.affected_high_m2)} ha) by {excess:.0%}.",
                    claimed_ha=ha(claimed_area_m2),
                    satellite_ha=ha(facts.affected_area_m2),
                    satellite_range_ha=[ha(facts.affected_low_m2), ha(facts.affected_high_m2)],
                    excess_fraction=round(min(excess, 99.0), 3),
                )
            )
        elif claimed_area_m2 < facts.affected_low_m2 * (1 - AREA_TOLERANCE):
            findings.append(
                _finding(
                    "claimed_area_below_satellite_range",
                    "area_mismatch",
                    5,
                    f"Claimed damaged area ({ha(claimed_area_m2)} ha) is below the satellite range "
                    f"({ha(facts.affected_low_m2)}-{ha(facts.affected_high_m2)} ha); the farmer may be "
                    "under-reporting or the damage is not crop loss.",
                    claimed_ha=ha(claimed_area_m2),
                    satellite_range_ha=[ha(facts.affected_low_m2), ha(facts.affected_high_m2)],
                )
            )

    if claimed_severity is not None:
        gap = SEVERITY_CLASSES.index(claimed_severity) - SEVERITY_CLASSES.index(facts.severity)
        rf_gap = (
            SEVERITY_CLASSES.index(claimed_severity) - SEVERITY_CLASSES.index(facts.rf_severity)
            if facts.rf_severity
            else None
        )
        if gap >= 2:
            # Both satellite methods disagreeing with the claim is stronger evidence than one.
            weight = 35 if rf_gap is None or rf_gap >= 2 else 20
            findings.append(
                _finding(
                    "claimed_severity_above_satellite",
                    "severity_mismatch",
                    weight,
                    f"Claimed damage level '{claimed_severity}' is {gap} levels above the satellite "
                    f"band '{facts.severity}'"
                    + (f" (Random Forest: '{facts.rf_severity}')." if facts.rf_severity else "."),
                    claimed=claimed_severity,
                    satellite=facts.severity,
                    random_forest=facts.rf_severity,
                )
            )
        elif gap == 1 and (rf_gap is None or rf_gap >= 1):
            findings.append(
                _finding(
                    "claimed_severity_one_level_above",
                    "severity_mismatch",
                    10,
                    f"Claimed damage level '{claimed_severity}' is one level above the satellite band "
                    f"'{facts.severity}'.",
                    claimed=claimed_severity,
                    satellite=facts.severity,
                    random_forest=facts.rf_severity,
                )
            )

    if facts.event_type == "fire" and facts.burnt_residue_m2 is not None:
        crop_m2 = facts.burnt_standing_crop_m2 or 0.0
        residue_m2 = facts.burnt_residue_m2
        if residue_m2 >= MIN_BURN_M2 and residue_m2 >= crop_m2:
            findings.append(
                _finding(
                    "burn_mostly_residue",
                    "cause_mismatch",
                    15,
                    f"The burn index shows {ha(residue_m2)} ha burnt on ground that was not green before the "
                    f"fire (likely residue burnt after harvest) and {ha(crop_m2)} ha of burnt standing crop; "
                    "check whether the crop had already been harvested.",
                    burnt_residue_ha=ha(residue_m2),
                    burnt_standing_crop_ha=ha(crop_m2),
                )
            )
        elif (
            crop_m2 + residue_m2 < MIN_BURN_M2 / 10
            and claimed_area_m2 is not None
            and claimed_area_m2 >= MIN_BURN_M2
        ):
            findings.append(
                _finding(
                    "no_burn_scar_detected",
                    "cause_mismatch",
                    20,
                    f"The claim reports a fire, but the burn index finds under {ha(MIN_BURN_M2 / 10)} ha burnt "
                    "in the field between the two scenes.",
                    burnt_ha=ha(crop_m2 + residue_m2),
                    claimed_ha=ha(claimed_area_m2),
                )
            )

    if facts.event_type in FLOOD_EVENTS and facts.flooded_other_m2 is not None:
        crop_m2 = facts.flooded_standing_crop_m2 or 0.0
        other_m2 = facts.flooded_other_m2
        if (
            crop_m2 + other_m2 < MIN_BURN_M2 / 10
            and claimed_area_m2 is not None
            and claimed_area_m2 >= MIN_BURN_M2
        ):
            findings.append(
                _finding(
                    "no_flood_water_detected",
                    "cause_mismatch",
                    15,
                    f"The claim reports a flood, but Sentinel-1 finds under {ha(MIN_BURN_M2 / 10)} ha of new "
                    "water in the field between the two acquisitions (water may have receded before the pass).",
                    flooded_ha=ha(crop_m2 + other_m2),
                    claimed_ha=ha(claimed_area_m2),
                )
            )
        elif other_m2 >= MIN_BURN_M2 and other_m2 >= crop_m2:
            findings.append(
                _finding(
                    "flood_mostly_on_bare_land",
                    "cause_mismatch",
                    10,
                    f"Sentinel-1 shows {ha(other_m2)} ha flooded on ground that was not green before the event and "
                    f"{ha(crop_m2)} ha on standing crop; check whether the crop had been sown.",
                    flooded_other_ha=ha(other_m2),
                    flooded_standing_crop_ha=ha(crop_m2),
                )
            )

    if not (facts.pre_acquired <= loss_date <= facts.post_acquired):
        findings.append(
            _finding(
                "loss_date_outside_imagery",
                "date_mismatch",
                20,
                f"The reported loss date {loss_date.isoformat()} is not between the pre-event "
                f"({facts.pre_acquired.isoformat()}) and post-event ({facts.post_acquired.isoformat()}) scenes, "
                "so the imagery may not show this loss.",
                loss_date=loss_date.isoformat(),
                pre_scene=facts.pre_acquired.isoformat(),
                post_scene=facts.post_acquired.isoformat(),
            )
        )

    limited = []
    if facts.observed_fraction < LOW_OBSERVED_FRACTION:
        limited.append(
            _finding(
                "low_observed_fraction",
                "coverage_gap",
                0,
                f"Only {facts.observed_fraction:.0%} of the field was observed cloud-free.",
                observed_fraction=round(facts.observed_fraction, 3),
            )
        )
    if facts.synthetic:
        limited.append(
            _finding("synthetic_imagery", "data_quality", 0, "The assessment used synthetic test imagery.")
        )
    findings += limited

    score = min(100, sum(f["weight"] for f in findings))
    if limited:
        verdict = "inconclusive"
        recommendation = (
            "The satellite evidence is too limited to verify this claim; arrange a field inspection or "
            "re-run the assessment with clearer imagery."
        )
    elif score >= 30:
        verdict = "major_inconsistency"
        recommendation = (
            "Possible over-claim or misreported loss. Inspect the field and request supporting evidence "
            "before any decision."
        )
    elif score >= 10:
        verdict = "minor_inconsistency"
        recommendation = "Verify the flagged items with the farmer or adjuster before deciding."
    else:
        verdict = "consistent"
        recommendation = "The claim is consistent with the satellite evidence; continue the standard review."
    return {
        "version": VERSION,
        "verdict": verdict,
        "risk_score": score,
        "recommendation": recommendation,
        "claimed": {
            "affected_area_ha": ha(claimed_area_m2) if claimed_area_m2 is not None else None,
            "severity": claimed_severity,
            "loss_date": loss_date.isoformat(),
        },
        "satellite": {
            "affected_area_ha": ha(facts.affected_area_m2),
            "range_ha": [ha(facts.affected_low_m2), ha(facts.affected_high_m2)],
            "severity": facts.severity,
            "random_forest_severity": facts.rf_severity,
        },
        "findings": findings,
        "notice": "Automated consistency check for decision support; it does not decide the claim.",
    }
