"""Automatic claim verification rules."""

from datetime import date

import pytest

from agrishield.services.verification import AssessmentFacts, verify_claim

HA = 10_000.0
FACTS = AssessmentFacts(
    field_area_m2=10 * HA,
    affected_area_m2=4 * HA,
    affected_low_m2=3.5 * HA,
    affected_high_m2=4.5 * HA,
    severity="high",  # 40 % of the field
    observed_fraction=0.98,
    pre_acquired=date(2026, 6, 20),
    post_acquired=date(2026, 7, 20),
    synthetic=False,
    rf_severity="high",
)
LOSS = date(2026, 7, 5)


def codes(r):
    return [f["code"] for f in r["findings"]]


def test_consistent_claim():
    r = verify_claim(4.2 * HA, "high", LOSS, FACTS)
    assert r["verdict"] == "consistent" and r["risk_score"] == 0 and r["findings"] == []
    assert r["satellite"]["range_ha"] == [3.5, 4.5] and r["claimed"]["affected_area_ha"] == 4.2


def test_overclaim_grades():
    minor = verify_claim(5.5 * HA, "high", LOSS, FACTS)  # 22 % above the 4.5 ha upper bound
    assert (
        codes(minor) == ["claimed_area_above_satellite_range"] and minor["verdict"] == "minor_inconsistency"
    )
    major = verify_claim(9 * HA, "high", LOSS, FACTS)  # 100 % above
    assert major["risk_score"] >= 30 and major["verdict"] == "major_inconsistency"
    assert major["findings"][0]["evidence"]["excess_fraction"] == 1.0


def test_claim_larger_than_field():
    r = verify_claim(15 * HA, None, LOSS, FACTS)
    assert codes(r) == ["claimed_area_exceeds_field"] and r["verdict"] == "major_inconsistency"


def test_severity_gap_weighted_by_random_forest_agreement():
    low_facts = AssessmentFacts(**{**FACTS.__dict__, "severity": "low", "rf_severity": "low"})
    both = verify_claim(None, "severe", LOSS, low_facts)
    assert both["findings"][0]["weight"] == 35 and both["verdict"] == "major_inconsistency"
    rf_agrees_with_farmer = AssessmentFacts(**{**FACTS.__dict__, "severity": "low", "rf_severity": "high"})
    one = verify_claim(None, "severe", LOSS, rf_agrees_with_farmer)
    assert one["findings"][0]["weight"] == 20 and one["verdict"] == "minor_inconsistency"


def test_loss_date_outside_imagery():
    r = verify_claim(4 * HA, "high", date(2026, 8, 1), FACTS)
    assert codes(r) == ["loss_date_outside_imagery"] and r["findings"][0]["category"] == "date_mismatch"


def test_under_claim_is_low_weight():
    r = verify_claim(1 * HA, "high", LOSS, FACTS)
    assert codes(r) == ["claimed_area_below_satellite_range"] and r["verdict"] == "consistent"


@pytest.mark.parametrize(("observed", "synthetic"), [(0.5, False), (0.98, True)])
def test_limited_evidence_is_inconclusive(observed, synthetic):
    facts = AssessmentFacts(**{**FACTS.__dict__, "observed_fraction": observed, "synthetic": synthetic})
    r = verify_claim(9 * HA, "severe", LOSS, facts)
    assert r["verdict"] == "inconclusive" and "inspection" in r["recommendation"]


def test_missing_claim_figures():
    r = verify_claim(None, None, LOSS, FACTS)
    assert codes(r) == ["claim_figures_missing"] and r["verdict"] == "consistent"


def test_fire_claim_on_residue_burn_is_flagged():
    from dataclasses import replace

    residue = replace(FACTS, event_type="fire", burnt_standing_crop_m2=0.5 * HA, burnt_residue_m2=6 * HA)
    r = verify_claim(4.2 * HA, "high", LOSS, residue)
    f = next(x for x in r["findings"] if x["code"] == "burn_mostly_residue")
    assert f["category"] == "cause_mismatch" and f["evidence"]["burnt_residue_ha"] == 6.0
    # the same burn layer on a flood claim says nothing about the cause
    assert codes(verify_claim(4.2 * HA, "high", LOSS, replace(residue, event_type="flood"))) == []
    # burnt standing crop supports a fire claim
    crop = replace(residue, burnt_standing_crop_m2=4 * HA, burnt_residue_m2=0.2 * HA)
    assert codes(verify_claim(4.2 * HA, "high", LOSS, crop)) == []


def test_fire_claim_without_burn_scar_is_flagged():
    from dataclasses import replace

    none = replace(FACTS, event_type="fire", burnt_standing_crop_m2=0.0, burnt_residue_m2=0.05 * HA)
    r = verify_claim(4.2 * HA, "high", LOSS, none)
    assert "no_burn_scar_detected" in codes(r) and r["verdict"] == "minor_inconsistency"
    # no burn layer (provider without SWIR-2): no burn finding either way
    assert codes(verify_claim(4.2 * HA, "high", LOSS, replace(none, burnt_residue_m2=None))) == []


def test_flood_claim_without_new_water_is_flagged():
    from dataclasses import replace

    dry = replace(FACTS, event_type="flood", flooded_standing_crop_m2=0.0, flooded_other_m2=0.02 * HA)
    r = verify_claim(4.2 * HA, "high", LOSS, dry)
    assert "no_flood_water_detected" in codes(r)
    # no SAR layer: no flood finding; a fire claim ignores the flood layer
    assert codes(verify_claim(4.2 * HA, "high", LOSS, replace(dry, flooded_other_m2=None))) == []
    assert codes(verify_claim(4.2 * HA, "high", LOSS, replace(dry, event_type="fire"))) == []


def test_flood_mostly_on_bare_land_is_flagged():
    from dataclasses import replace

    bare = replace(FACTS, event_type="cyclone", flooded_standing_crop_m2=0.5 * HA, flooded_other_m2=3.0 * HA)
    assert "flood_mostly_on_bare_land" in codes(verify_claim(4.2 * HA, "high", LOSS, bare))
    wet_crop = replace(bare, flooded_standing_crop_m2=3.5 * HA, flooded_other_m2=0.5 * HA)
    assert codes(verify_claim(4.2 * HA, "high", LOSS, wet_crop)) == []
