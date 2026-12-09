"""Random Forest severity classifier: features, training round trip, load gate, pipeline integration."""

from __future__ import annotations

import dataclasses
import json

import numpy as np
import pytest

from agrishield.config import ConfigError, load_settings
from agrishield.ml import train_rf
from agrishield.ml.severity import SEVERITY_CLASSES, severity_for, severity_index
from agrishield.ml.severity_rf import (
    FUSION_FEATURES,
    OPTICAL_FEATURES,
    RandomForestSeverityModel,
    SeverityModelUnavailable,
    field_features,
    optical_layers,
    sar_layers,
)
from agrishield.pipeline.assessment import compute_assessment
from agrishield.pipeline.inference.baseline import SpectralChangeBaseline
from agrishield.pipeline.providers.fixture import FixtureImageryProvider
from agrishield.pipeline.registry import _load_severity, get_severity_model

from .test_unit_config_geometry import BASE
from .test_unit_pipeline_observability import FIELD, POST, PRE


def _bands(rng, shape, ndvi_level):
    red = rng.uniform(0.03, 0.06, shape).astype("float32")
    nir = (red * (1 + ndvi_level) / (1 - ndvi_level)).astype("float32")
    return {"B03": red * 1.2, "B04": red, "B08": nir, "B11": rng.uniform(0.1, 0.2, shape).astype("float32")}


def test_severity_bands():
    assert [severity_for(f) for f in (0.0, 0.1, 0.3, 0.5, 0.9, 1.0)] == [
        "none",
        "low",
        "moderate",
        "high",
        "severe",
        "severe",
    ]
    assert severity_index(0.5) == SEVERITY_CLASSES.index("high")


def test_field_features_shapes_and_sar_gate():
    rng = np.random.default_rng(0)
    shape = (16, 16)
    opt = optical_layers(_bands(rng, shape, 0.7), _bands(rng, shape, 0.2))
    valid = np.ones(shape, bool)
    o, f = field_features(opt, valid)
    assert o.shape == (len(OPTICAL_FEATURES),) and f is None and np.all(np.isfinite(o))
    assert o[OPTICAL_FEATURES.index("frac_ndvi_drop_0.2")] == 1.0  # NDVI fell from 0.7 to 0.2 everywhere
    vv, vh = np.full(shape, -10.0), np.full(shape, -17.0)
    sar = sar_layers(vv, vh, vv - 5, vh - 5)
    o2, f2 = field_features(opt, valid, sar, np.ones(shape, bool))
    assert f2.shape == (len(FUSION_FEATURES),) and np.array_equal(o2, f2[: len(o2)])
    assert f2[FUSION_FEATURES.index("frac_vv_drop_3db")] == 1.0
    sparse = np.zeros(shape, bool)
    sparse[0, :4] = True  # SAR valid on far less than half of the field
    assert field_features(opt, valid, sar, sparse)[1] is None
    empty_o, _ = field_features(opt, np.zeros(shape, bool))
    assert np.all(np.isnan(empty_o))


def _tiles(tmp_path, n_events=12):
    """Synthetic tiles whose damage share drives the NDVI drop, so a forest can learn it."""
    rng = np.random.default_rng(1)
    entries = []
    for e in range(n_events):
        x = np.zeros((10, 64, 64), "float32")
        y = np.zeros((64, 64), "uint8")
        for r in range(0, 64, 16):
            for c in range(0, 64, 16):
                frac = rng.uniform()
                dmg = rng.uniform(size=(16, 16)) < frac
                y[r : r + 16, c : c + 16] = dmg
        pre, post = _bands(rng, (64, 64), 0.7), _bands(rng, (64, 64), 0.7)
        post["B08"] = np.where(y == 1, post["B04"] * 1.2, post["B08"]).astype("float32")
        for i, b in enumerate(("B03", "B04", "B08", "B11")):
            x[i], x[4 + i] = pre[b], post[b]
        s1 = np.stack([np.full((64, 64), -10.0), np.full((64, 64), -17.0)] * 2).astype("float32")
        s1[2] -= 4 * y
        path = tmp_path / f"t{e}.npz"
        np.savez(path, x=x, y=y, valid=np.ones((64, 64), bool), s1=s1, s1_valid=np.ones((64, 64), bool))
        entries.append(
            {
                "sample_id": f"t{e}",
                "region": f"ev{e}",
                "season": "2025",
                "hazard": "Flooded",
                "path": str(path),
            }
        )
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(entries))
    return manifest


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("rf")
    manifest = _tiles(tmp)
    out = tmp / "run"
    train_rf.main(
        [
            "--manifest",
            str(manifest),
            "--out",
            str(out),
            "--patch",
            "16",
            "--trees",
            "40",
            "--search-trees",
            "10",
            "--val-frac",
            "0.25",
            "--test-frac",
            "0.25",
        ]
    )
    return out


def test_training_writes_report_and_beats_chance(trained):
    report = json.loads((trained / "evaluation_report.json").read_text())
    assert report["approval"]["status"] == "pending_client_review"
    assert report["classes"] == list(SEVERITY_CLASSES)
    for variant in ("optical", "fusion"):
        r = report[variant]
        assert r["test"]["macro_f1"] > 0.4  # learnable synthetic signal
        assert r["test"]["confusion_matrix"]["labels"] == list(SEVERITY_CLASSES)
        assert "rule_based_baseline_same_test_patches" in r
        assert r["feature_importance_permutation_test_top15"]
    splits = json.loads((trained / "splits.json").read_text())
    assert not set(splits["train"]) & set(splits["test"])


def test_load_and_predict(trained):
    model = RandomForestSeverityModel.load(
        str(trained / "rf_severity.joblib"), str(trained / "evaluation_report.json")
    )
    rng = np.random.default_rng(3)
    opt = optical_layers(_bands(rng, (16, 16), 0.7), _bands(rng, (16, 16), 0.7))
    o, _ = field_features(opt, np.ones((16, 16), bool))
    pred = model.predict(o, None)
    assert pred.variant == "optical" and pred.severity in SEVERITY_CLASSES
    assert abs(sum(pred.probabilities.values()) - 1) < 1e-3
    with pytest.raises(SeverityModelUnavailable):
        model.predict(np.full_like(o, np.nan), None)


def test_load_refuses_tampered_bundle_and_version_mismatch(trained, tmp_path):
    report = json.loads((trained / "evaluation_report.json").read_text())
    bad = tmp_path / "report.json"
    bad.write_text(json.dumps({**report, "bundle_sha256": "0" * 64}))
    with pytest.raises(SeverityModelUnavailable, match="checksum"):
        RandomForestSeverityModel.load(str(trained / "rf_severity.joblib"), str(bad))
    bad.write_text(json.dumps({**report, "sklearn_version": "0.0.1"}))
    with pytest.raises(SeverityModelUnavailable, match="scikit-learn"):
        RandomForestSeverityModel.load(str(trained / "rf_severity.joblib"), str(bad))


class FakeSeverity:
    name, version, dataset_version = "fake-rf", "0", "test"
    approval_status = "pending_client_review"
    test_metrics = {"optical": {"macro_f1": 0.5}}

    def __init__(self, label="severe", fail=False):
        self.label, self.fail = label, fail

    def predict(self, o, f):
        from agrishield.ml.severity_rf import SeverityPrediction

        if self.fail:
            raise SeverityModelUnavailable("broken")
        return SeverityPrediction(
            self.label, {c: float(c == self.label) for c in SEVERITY_CLASSES}, "optical"
        )


def _run(model):
    return compute_assessment(
        FIELD, PRE, POST, 40, FixtureImageryProvider("damage"), SpectralChangeBaseline(), severity_model=model
    )


def test_pipeline_records_rf_severity_without_changing_official_figures():
    base = _run(None)
    r = _run(FakeSeverity("severe"))
    rf = r.parameters["rf_severity"]
    assert rf["status"] == "ok" and rf["severity"] == "severe" and rf["sensors"] == "Sentinel-2 only"
    assert rf["area_based_severity"] == base.severity and rf["agrees_with_area_band"] is False
    assert (r.severity, r.affected_area_m2) == (base.severity, base.affected_area_m2)
    assert any("Random Forest" in line for line in r.limitations)
    assert "rf_severity" not in base.parameters


def test_pipeline_survives_rf_failure():
    r = _run(FakeSeverity(fail=True))
    assert r.parameters["rf_severity"]["status"] == "failed"
    assert r.severity in SEVERITY_CLASSES


def test_registry_gate(trained):
    env = {**BASE}
    assert get_severity_model(load_settings(env)) is None
    with pytest.raises(ConfigError):
        load_settings({**env, "RF_SEVERITY_MODEL": "x.joblib"})
    paths = {
        "RF_SEVERITY_MODEL": str(trained / "rf_severity.joblib"),
        "RF_SEVERITY_REPORT": str(trained / "evaluation_report.json"),
    }
    _load_severity.cache_clear()
    assert get_severity_model(load_settings({**env, **paths})) is not None  # development: allowed
    staging = dataclasses.replace(load_settings({**env, **paths}), app_env="staging")
    assert get_severity_model(staging) is None  # unapproved: disabled outside development
    _load_severity.cache_clear()
    assert get_severity_model(load_settings({**env, **paths, "RF_SEVERITY_REPORT": "missing.json"})) is None
