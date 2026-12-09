"""The experimental AI comparison layer: dev-only, separate from the assessment figures, never fatal."""

from __future__ import annotations

import json

import numpy as np
import pytest

from agrishield.config import ConfigError, load_settings
from agrishield.ml.inputs import IN_CHANNELS
from agrishield.pipeline.assessment import compute_assessment
from agrishield.pipeline.inference.baseline import SpectralChangeBaseline
from agrishield.pipeline.providers.fixture import FixtureImageryProvider
from agrishield.pipeline.registry import get_preview_model

from .test_unit_config_geometry import BASE
from .test_unit_pipeline_observability import FIELD, POST, PRE


class FakePreview:
    name = "fake-preview"
    version = "0"
    dataset_version = "test"
    approval_status = "pending_client_review"
    threshold = 0.5
    test_metrics = {"f1": 0.5}
    test_samples = 3

    def __init__(self, value=1.0, fail=False):
        self.value, self.fail, self.seen = value, fail, None

    def predict_proba(self, x):
        self.seen = x
        if self.fail:
            raise RuntimeError("CUDA out of memory")
        return np.full(x.shape[1:], self.value, dtype="float32")


def run(preview=None):
    return compute_assessment(
        FIELD,
        PRE,
        POST,
        40,
        FixtureImageryProvider("damage"),
        SpectralChangeBaseline(),
        preview_model=preview,
    )


def test_preview_adds_separate_layer_without_changing_assessment_figures():
    base, fake = run(), FakePreview(value=1.0)
    with_ai = run(fake)
    for attr in ("affected_area_m2", "affected_low_m2", "affected_high_m2", "affected_fraction", "severity"):
        assert getattr(with_ai, attr) == getattr(base, attr)
    assert fake.seen.shape[0] == IN_CHANNELS and np.isfinite(fake.seen).all()
    ai = with_ai.parameters["experimental_ai"]
    assert ai["status"] == "ok" and ai["approval_status"] == "pending_client_review"
    assert "EXPERIMENTAL" in ai["notice"]
    # probability 1 everywhere => every observed field pixel flagged
    assert ai["affected_area_m2"] == pytest.approx(with_ai.observed_area_m2, rel=1e-6)
    names = {o.name for o in with_ai.outputs}
    assert {"ai_preview_mask.png", "ai_preview_mask.tif"} <= names
    assert any("EXPERIMENTAL" in lim for lim in with_ai.limitations)
    assert "experimental_ai" not in base.parameters
    assert not {"ai_preview_mask.png"} & {o.name for o in base.outputs}


def test_preview_failure_is_recorded_not_fatal():
    r = run(FakePreview(fail=True))
    assert r.parameters["experimental_ai"]["status"] == "failed"
    assert r.parameters["experimental_ai"]["error_type"] == "RuntimeError"
    assert "ai_preview_mask.png" not in {o.name for o in r.outputs}
    assert r.affected_area_m2 == run().affected_area_m2


def test_preview_settings_must_be_paired_and_dev_only():
    with pytest.raises(ConfigError, match="set together"):
        load_settings({**BASE, "ML_PREVIEW_CHECKPOINT": "c.pt"})
    with pytest.raises(ConfigError, match="APP_ENV=development"):
        load_settings(
            {**BASE, "APP_ENV": "test", "ML_PREVIEW_CHECKPOINT": "c.pt", "ML_PREVIEW_REPORT": "r.json"}
        )
    s = load_settings({**BASE, "ML_PREVIEW_CHECKPOINT": "c.pt", "ML_PREVIEW_REPORT": "r.json"})
    assert s.ml_preview_checkpoint == "c.pt"


def test_unloadable_preview_model_is_skipped(tmp_path):
    report = tmp_path / "r.json"
    report.write_text(json.dumps({"threshold": 0.5, "checkpoint_sha256": "0" * 64}), encoding="utf-8")
    s = load_settings(
        {**BASE, "ML_PREVIEW_CHECKPOINT": str(tmp_path / "missing.pt"), "ML_PREVIEW_REPORT": str(report)}
    )
    assert get_preview_model(s) is None  # missing checkpoint (or no torch) => no preview, no crash
    assert get_preview_model(load_settings(BASE)) is None


@pytest.mark.skipif(
    __import__("importlib").util.find_spec("torch") is None, reason="optional ml extra not installed"
)
def test_preview_model_checks_checksum_and_pads_odd_shapes(tmp_path):
    import hashlib

    import torch

    from agrishield.ml.unet import UNetPreviewModel, UNetResNet50
    from agrishield.pipeline.inference.base import ModelUnavailable

    ckpt = tmp_path / "m.pt"
    torch.save(UNetResNet50().state_dict(), ckpt)
    report = tmp_path / "r.json"
    report.write_text(json.dumps({"threshold": 0.4, "checkpoint_sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(ModelUnavailable):
        UNetPreviewModel.load(str(ckpt), str(report))
    sha = hashlib.sha256(ckpt.read_bytes()).hexdigest()
    report.write_text(
        json.dumps({"threshold": 0.4, "checkpoint_sha256": sha, "n_samples": 2}), encoding="utf-8"
    )
    m = UNetPreviewModel.load(str(ckpt), str(report))
    p = m.predict_proba(np.zeros((IN_CHANNELS, 37, 53), dtype="float32"))
    assert p.shape == (37, 53) and np.isfinite(p).all() and ((p >= 0) & (p <= 1)).all()
    assert m.approval_status == "unknown" and m.test_samples == 2
