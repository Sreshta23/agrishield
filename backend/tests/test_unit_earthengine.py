"""Earth Engine provider logic with a fake client (no network): search, grid, scaling, SAR, errors."""

from __future__ import annotations

from datetime import UTC, date, datetime

import numpy as np
import pytest

from agrishield.config import ConfigError, load_settings
from agrishield.ml.severity import SEVERITY_CLASSES
from agrishield.ml.severity_rf import SeverityPrediction
from agrishield.pipeline.assessment import compute_assessment
from agrishield.pipeline.inference.baseline import SpectralChangeBaseline
from agrishield.pipeline.providers.base import ProviderPermanentError, ProviderQuotaError
from agrishield.pipeline.providers.earthengine import (
    S1_COLLECTION,
    S2_COLLECTION,
    EarthEngineImageryProvider,
    _classify,
    _grid_for,
)
from agrishield.services.geometry import validate_boundary

from .test_unit_config_geometry import BASE
from .test_unit_pipeline_observability import FIELD

PRE_T = datetime(2026, 6, 20, 5, 30, tzinfo=UTC)
POST_T = datetime(2026, 7, 15, 5, 30, tzinfo=UTC)


class FakeEE:
    def __init__(self, with_sar=True, damage=True):
        self.with_sar, self.damage, self.calls = with_sar, damage, []

    def list_s2(self, aoi, start, end, max_cloud_pct):
        t = PRE_T if start < date(2026, 7, 1) else POST_T
        return [
            {
                "id": f"{S2_COLLECTION}/{t:%Y%m%d}_T44QKE",
                "system:time_start": int(t.timestamp() * 1000),
                "CLOUDY_PIXEL_PERCENTAGE": 3.5,
                "PROCESSING_BASELINE": "05.11",
                "SPACECRAFT_NAME": "Sentinel-2B",
                "MGRS_TILE": "44QKE",
            }
        ]

    def nearest_s1(self, aoi, when, max_days):
        if not self.with_sar:
            return None
        return {
            "id": f"{S1_COLLECTION}/S1A_IW_{when:%Y%m%d}",
            "system:time_start": int(when.timestamp() * 1000) + 86_400_000,
            "orbitProperties_pass": "ASCENDING",
            "platform_number": "A",
        }

    def pixels(self, image_id, bands, grid):
        self.calls.append((image_id, tuple(bands), grid["dimensions"]["width"], grid["crsCode"]))
        h, w = grid["dimensions"]["height"], grid["dimensions"]["width"]
        post = "20260715" in image_id
        if "VV" in bands:
            return {"VV": np.full((h, w), -9.0 - (4.0 if post else 0.0)), "VH": np.full((h, w), -16.0)}
        nir = 1500.0 if (post and self.damage) else 3500.0
        out = {"B3": np.full((h, w), 700.0), "B4": np.full((h, w), 500.0), "B8": np.full((h, w), nir)}
        out["B11"] = np.full((h, w), 1800.0)
        out["B12"] = np.full((h, w), 2600.0 if (post and self.damage) else 1200.0)  # fire raises SWIR-2
        out["SCL"] = np.full((h, w), 4.0)  # vegetation
        out["B3"][0, 0] = 0  # one no-data pixel
        return out


def test_grid_is_utm_10m_snapped_with_margin():
    crs, transform, (h, w) = _grid_for(FIELD)
    assert crs.to_epsg() == 32644 and transform.a == 10 and transform.e == -10
    assert transform.c % 10 == 0 and transform.f % 10 == 0
    assert 100 < w < 140 and 90 < h < 130  # ~1.06 x 0.89 km plus 100 m margins
    huge = validate_boundary(
        {
            "type": "Polygon",
            "coordinates": [[[78.0, 17.0], [78.09, 17.0], [78.09, 17.09], [78.0, 17.09], [78.0, 17.0]]],
        }
    ).geojson
    with pytest.raises(ProviderPermanentError):
        _grid_for(
            {**huge, "coordinates": [[[78.0, 17.0], [78.3, 17.0], [78.3, 17.3], [78.0, 17.3], [78.0, 17.0]]]}
        )


def test_search_and_fetch_scale_reflectance_and_attach_sar():
    fake = FakeEE()
    p = EarthEngineImageryProvider(fake)
    refs = p.search(FIELD, date(2026, 6, 1), date(2026, 6, 30), 40)
    assert (
        refs[0].platform == "sentinel-2b" and refs[0].cloud_cover_pct == 3.5 and refs[0].acquired_at == PRE_T
    )
    scene = p.fetch(refs[0], FIELD)
    assert scene.bands["B08"][5, 5] == pytest.approx(0.35) and np.isnan(scene.bands["B03"][0, 0])
    assert scene.scl.dtype == np.uint8 and scene.sar is not None and scene.sar["VV"][3, 3] == -9.0
    assert scene.sar_ref.metadata["days_from_optical"] == 1.0 and scene.sar_ref.platform == "sentinel-1a"
    assert {c[0].split("/")[0] for c in fake.calls} == {"COPERNICUS"} and fake.calls[0][3] == "EPSG:32644"
    assert not p.synthetic and "Copernicus" in p.terms


def test_fetch_without_sar_notes_optical_only():
    p = EarthEngineImageryProvider(FakeEE(with_sar=False))
    scene = p.fetch(p.search(FIELD, date(2026, 6, 1), date(2026, 6, 30), 40)[0], FIELD)
    assert scene.sar is None and any("optical only" in n for n in scene.notes)


class CaptureRF:
    name, version, dataset_version, approval_status = "rf", "0", "t", "pending_client_review"
    test_metrics: dict = {}

    def __init__(self):
        self.fusion = None

    def predict(self, opt, fusion):
        self.fusion = fusion
        variant = "fusion" if fusion is not None else "optical"
        return SeverityPrediction("severe", {c: float(c == "severe") for c in SEVERITY_CLASSES}, variant)


def test_full_assessment_on_earth_engine_data_uses_sar_fusion():
    rf = CaptureRF()
    r = compute_assessment(
        FIELD,
        (date(2026, 6, 1), date(2026, 6, 30)),
        (date(2026, 7, 10), date(2026, 8, 5)),
        40,
        EarthEngineImageryProvider(FakeEE()),
        SpectralChangeBaseline(),
        severity_model=rf,
    )
    assert r.severity == "severe" and r.affected_fraction > 0.9  # NDVI 0.75 -> 0.50 everywhere
    assert rf.fusion is not None and r.parameters["rf_severity"]["sensors"] == "Sentinel-2 + Sentinel-1 SAR"
    assert not any("SYNTHETIC" in line for line in r.limitations)
    burn = r.metrics["burn"]  # NBR 0.49 -> -0.27: the whole (green) field burnt
    assert burn["status"] == "ok" and burn["burnt_standing_crop_m2"] > 0.9 * r.field_area_pixels_m2
    assert burn["burnt_residue_m2"] == 0 and "Burn index" in r.summary
    assert {"burn_mask.tif", "burn_scars.png"} <= {o.name for o in r.outputs}
    flood = r.metrics["sar_flood"]  # VV -9 -> -13 dB: a 4 dB drop, but not dark enough for open water
    assert flood["status"] == "ok" and flood["flooded_area_m2"] == 0.0
    assert {"sar_flood_mask.tif", "sar_flood.png"} <= {o.name for o in r.outputs}


def test_error_classification():
    assert isinstance(
        _classify(Exception("User memory limit exceeded; Too many concurrent aggregations")),
        ProviderQuotaError,
    )
    assert _classify(Exception("Request timed out")).transient
    assert _classify(Exception("Image.load: Image asset 'x' not found")).code == "no_eligible_imagery"
    assert _classify(Exception("Invalid argument")).code == "provider_rejected"


def test_config_requires_project():
    with pytest.raises(ConfigError, match="GEE_PROJECT"):
        load_settings({**BASE, "IMAGERY_PROVIDER": "earthengine"})
    with pytest.raises(ConfigError, match="IMAGERY_PROVIDER"):
        load_settings({**BASE, "IMAGERY_PROVIDER": "planet"})
    s = load_settings({**BASE, "IMAGERY_PROVIDER": "earthengine", "GEE_PROJECT": "my-project"})
    assert s.gee_project == "my-project" and "my-project" not in repr(s)
