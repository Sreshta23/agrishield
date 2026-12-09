"""Unit tests: evaluation metrics and leakage-safe splits (Prompt 13)."""

import importlib.util

import numpy as np
import pytest

from agrishield.ml.metrics import (
    bootstrap_ci,
    expected_calibration_error,
    segmentation_metrics,
    subgroup_metrics,
)
from agrishield.ml.splits import Sample, assert_no_leakage, split_by_group


def test_segmentation_metrics_known_values():
    truth = np.array([[1, 1, 0, 0]], bool)
    pred = np.array([[1, 0, 1, 0]], bool)
    m = segmentation_metrics(pred, truth)
    assert (m.tp, m.fp, m.fn, m.tn) == (1, 1, 1, 1)
    assert m.precision == 0.5 and m.recall == 0.5 and m.f1 == 0.5 and m.iou == pytest.approx(1 / 3, abs=1e-6)
    assert m.area_error_fraction == 0.0


def test_metrics_ignore_invalid_pixels_and_handle_empty():
    truth = np.zeros((2, 2), bool)
    m = segmentation_metrics(truth, truth, valid=np.zeros((2, 2), bool))
    assert m.iou is None and m.precision is None


def test_calibration_perfect_and_bad():
    rng = np.random.default_rng(0)
    p = rng.uniform(size=200_000)
    y = rng.uniform(size=p.size) < p
    assert expected_calibration_error(p, y) < 0.01
    assert expected_calibration_error(np.full(1000, 0.9), np.zeros(1000)) == pytest.approx(0.9)


def test_bootstrap_ci_contains_mean():
    lo, hi = bootstrap_ci([0.5, 0.6, 0.7, 0.55, 0.65], n_boot=500)
    assert lo <= 0.6 <= hi


def test_subgroups():
    out = subgroup_metrics(
        [{"region": "A", "tp": 5, "fp": 5, "fn": 0}, {"region": "B", "tp": 0, "fp": 0, "fn": 4}], "region"
    )
    assert out["A"]["iou"] == 0.5 and out["B"]["recall"] == 0.0


def test_group_split_has_no_spatial_leakage():
    samples = [Sample(f"s{i}", f"tile{i % 37}", "2025") for i in range(2000)]
    splits = split_by_group(samples)
    assert sum(len(v) for v in splits.values()) == 2000 and all(splits.values())
    regions = {k: {s.region for s in v} for k, v in splits.items()}
    assert not (regions["train"] & regions["val"]) and not (regions["train"] & regions["test"])
    assert split_by_group(samples) == splits  # deterministic


def test_temporal_holdout_and_leakage_detection():
    samples = [Sample(f"s{i}", f"tile{i % 10}", "2026" if i % 5 == 0 else "2025") for i in range(100)]
    splits = split_by_group(samples, test_seasons=["2026"])
    assert {s.season for s in splits["test"]} >= {"2026"}
    with pytest.raises(ValueError, match="spatial leakage"):
        assert_no_leakage({"train": [Sample("a", "r1", "x")], "val": [Sample("b", "r1", "x")], "test": []})


@pytest.mark.ml
@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="optional ml extra not installed")
def test_unet_forward_shape():  # pragma: no cover - runs only with torch installed
    import torch

    from agrishield.ml.unet import UNetResNet50

    out = UNetResNet50()(torch.zeros(1, 10, 96, 80))
    assert out.shape == (1, 1, 96, 80)


def test_evaluation_report_structure_and_gate(tmp_path):
    import json

    from agrishield.ml.evaluate import EvalSample, build_report, write_report

    rng = np.random.default_rng(1)
    samples = []
    for i in range(6):
        truth = rng.uniform(size=(20, 20)) < 0.3
        probs = np.clip(truth * 0.7 + rng.uniform(0, 0.3, size=truth.shape), 0, 1)
        samples.append(
            EvalSample(f"s{i}", "north" if i < 3 else "south", "2025", probs, truth, np.ones_like(truth))
        )
    ckpt = tmp_path / "c.pt"
    ckpt.write_bytes(b"weights")
    rep = build_report(
        samples,
        threshold=0.5,
        model_version="0.1.0",
        dataset_version="ds-1",
        code_version="abc",
        checkpoint_path=str(ckpt),
    )
    assert rep["overall"]["iou"] > 0.9 and set(rep["by_region"]) == {"north", "south"}
    assert rep["approval"]["status"] == "pending_client_review"  # never self-approved
    assert any("fewer than 30" in x for x in rep["limitations"])
    assert len(rep["checkpoint_sha256"]) == 64
    write_report(rep, str(tmp_path / "r.json"))
    assert json.loads((tmp_path / "r.json").read_text())["n_samples"] == 6
    with pytest.raises(ValueError):
        build_report([], threshold=0.5, model_version="x", dataset_version="x", code_version="x")


def test_unevaluated_model_cannot_be_selected(monkeypatch):
    from types import SimpleNamespace

    from agrishield.pipeline import registry
    from agrishield.pipeline.inference.base import ModelUnavailable

    monkeypatch.delenv("MODEL_CHECKPOINT_PATH", raising=False)
    monkeypatch.delenv("MODEL_EVALUATION_REPORT", raising=False)
    with pytest.raises(ModelUnavailable, match="approved evaluation"):
        registry.get_model(SimpleNamespace(damage_model="unet-resnet50"))


def test_sanitize_inputs_removes_infinities_and_masks_invalid():
    from agrishield.ml.inputs import IN_CHANNELS, sanitize_inputs

    x = np.full((IN_CHANNELS, 2, 2), 0.3, dtype="float32")
    x[0, 0, 0] = np.inf  # seen in real CropDamage-Bench rasters; nan_to_num made it 3.4e38
    x[1, 0, 1] = np.nan
    x[2, 1, 0] = 7.0  # implausible reflectance
    x[9, 1, 1] = -4.0  # implausible NDVI
    valid = np.array([[True, True], [True, False]])
    out = sanitize_inputs(x, valid)
    assert np.isfinite(out).all()
    assert out[0, 0, 0] == 0.0 and out[1, 0, 1] == 0.0
    assert out[2, 1, 0] == 1.5
    assert (out[:, 1, 1] == 0.0).all()  # invalid pixel zeroed in every channel
    assert out[3, 0, 0] == np.float32(0.3)


def test_sanitize_inputs_rejects_wrong_channel_count():
    from agrishield.ml.inputs import sanitize_inputs

    with pytest.raises(ValueError):
        sanitize_inputs(np.zeros((3, 4, 4), dtype="float32"))
