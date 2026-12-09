"""Unit tests: imagery pipeline fixtures (REQ-P3, REQ-P4), area/severity, log redaction, audit metadata."""

import logging
from datetime import date

import numpy as np
import pytest

from agrishield.observability import JsonFormatter, redact, redact_text
from agrishield.pipeline.assessment import InsufficientCoverage, compute_assessment, severity_for
from agrishield.pipeline.inference.baseline import SpectralChangeBaseline
from agrishield.pipeline.preprocess import Features
from agrishield.pipeline.providers.base import NoImageryError, ProviderTransientError
from agrishield.pipeline.providers.fixture import FixtureImageryProvider
from agrishield.services.geometry import validate_boundary

FIELD = validate_boundary(
    {
        "type": "Polygon",
        "coordinates": [[[78.40, 17.40], [78.41, 17.40], [78.41, 17.408], [78.40, 17.408], [78.40, 17.40]]],
    }
).geojson
PRE = (date(2026, 6, 1), date(2026, 6, 30))
POST = (date(2026, 7, 10), date(2026, 8, 5))


def run(scenario, max_cloud=40):
    return compute_assessment(
        FIELD, PRE, POST, max_cloud, FixtureImageryProvider(scenario), SpectralChangeBaseline()
    )


def test_damage_scenario_outputs_provenance_and_uncertainty():
    r = run("damage")
    assert r.affected_low_m2 <= r.affected_area_m2 <= r.affected_high_m2
    assert 0 < r.affected_fraction < 1 and r.severity in {"moderate", "high"}
    assert r.limitations[0].startswith("SYNTHETIC TEST DATA")
    assert r.pre.ref.source_id.startswith("FIXTURE_S2_") and r.pre.ref.acquired_at < r.post.ref.acquired_at
    assert r.uncertainty["confidence_kind"] == "heuristic_uncalibrated"
    assert {o.name for o in r.outputs} >= {
        "damage_mask.tif",
        "pre_ndvi.tif",
        "post_ndvi.tif",
        "damage_mask.png",
    }
    assert "geodesic" in r.parameters["area_method"]


def test_outputs_reproducible():
    a, b = run("damage"), run("damage")
    assert [o.sha256 for o in a.outputs] == [o.sha256 for o in b.outputs]
    assert a.affected_area_m2 == b.affected_area_m2


def test_no_damage_scenario():
    r = run("no_damage")
    assert r.severity == "none" and r.affected_area_m2 < 0.01 * r.field_area_m2


def test_partial_coverage_widens_interval_and_records_limitation():
    full, part = run("damage"), run("partial")
    assert part.uncertainty["observed_fraction"] < 0.9
    assert (part.affected_high_m2 - part.affected_low_m2) > (full.affected_high_m2 - full.affected_low_m2)
    assert any("Partial observation" in m for m in part.limitations)


def test_crs_mismatch_is_reprojected_not_mixed():
    r, ref = run("crs_mismatch"), run("damage")
    assert r.post.alignment["reprojected"] and r.post.alignment["from_crs"] == "EPSG:3857"
    assert r.affected_area_m2 == pytest.approx(ref.affected_area_m2, rel=0.02)
    assert any("reprojected" in m for m in r.limitations)


def test_cloudy_fails_with_explicit_code():
    with pytest.raises(InsufficientCoverage) as exc:
        run("cloudy")
    assert exc.value.code == "insufficient_valid_coverage"


def test_no_imagery_and_cloud_filter():
    with pytest.raises(NoImageryError):
        run("no_imagery")
    with pytest.raises(NoImageryError):
        run("damage", max_cloud=0)


def test_provider_error_is_transient():
    with pytest.raises(ProviderTransientError) as exc:
        run("transient_error")
    assert exc.value.transient


@pytest.mark.parametrize(
    ("fraction", "label"),
    [
        (0.0, "none"),
        (0.049, "none"),
        (0.05, "low"),
        (0.3, "moderate"),
        (0.5, "high"),
        (0.9, "severe"),
        (1.0, "severe"),
    ],
)
def test_severity_bands(fraction, label):
    assert severity_for(fraction) == label


def test_baseline_thresholds_and_confidence_bounds():
    pre = np.full((4, 4), 0.8, dtype="float32")
    post = pre.copy()
    post[:2] = 0.3  # drop 0.5 → damaged
    feats = lambda ndvi: Features(ndvi=ndvi, ndmi=ndvi, ndwi=ndvi, valid=np.ones_like(ndvi, bool))  # noqa: E731
    pred = SpectralChangeBaseline().predict(feats(pre), feats(post), np.ones((4, 4), bool))
    assert pred.damaged.sum() == 8 and 0 <= pred.confidence <= 0.8


# ---- observability -------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "leak"),
    [
        ("Authorization: Bearer abc.def.ghi", "abc.def"),
        ("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig", "eyJzdWIi"),
        ("postgresql+psycopg://agrishield_api:s3cr3t@db:6543/postgres", "s3cr3t"),
        ("https://x/storage/v1/object/sign/b/k?token=SIGNED123&download=a", "SIGNED123"),
    ],
)
def test_text_redaction(raw, leak):
    assert leak not in redact_text(raw)


def test_structured_redaction_and_formatter():
    data = redact({"password": "p", "nested": {"api_key": "k", "ok": 1}, "email": "a@b.c"})
    assert data == {
        "password": "[REDACTED]",
        "nested": {"api_key": "[REDACTED]", "ok": 1},
        "email": "[REDACTED]",
    }
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, "conn %s", ("postgresql://u:pw@h/db",), None)
    rec.token = "secret-token"
    out = JsonFormatter().format(rec)
    assert "pw@" not in out and "secret-token" not in out


def test_audit_metadata_allowlist():
    from agrishield.services.audit import _sanitize

    assert _sanitize({"status": "active", "email": "x@y", "notes": "farmer name", "description": "pii"}) == {
        "status": "active"
    }
