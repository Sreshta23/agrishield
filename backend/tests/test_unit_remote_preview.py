"""The U-Net preview served from a Hugging Face Space (no torch on the API host).

The remote model must behave exactly like the local one for the pipeline: same attributes, same
``predict_proba`` contract, and every failure surfaces as ``ModelUnavailable`` so the assessment carries on.
"""

from __future__ import annotations

import json

import numpy as np
import pytest
import requests

from agrishield.config import ConfigError, load_settings
from agrishield.ml.codec import decode_array, encode_array
from agrishield.ml.inputs import IN_CHANNELS
from agrishield.ml.remote_preview import RemoteUNetPreviewModel
from agrishield.pipeline.inference.base import ModelUnavailable
from agrishield.pipeline.registry import get_preview_model

from .test_unit_config_geometry import BASE

SPACE = "https://owner-agrishield-unet.hf.space"
SHA = "b7" * 32


@pytest.fixture
def report(tmp_path):
    p = tmp_path / "evaluation_report.json"
    p.write_text(
        json.dumps(
            {
                "model_version": "unet-ssl4eo-v1",
                "dataset_version": "cropdamage-bench",
                "threshold": 0.35,
                "checkpoint_sha256": SHA,
                "approval": {"status": "pending_client_review"},
                "overall": {
                    "precision": 0.6,
                    "recall": 0.91,
                    "f1": 0.73,
                    "iou": 0.57,
                    "area_error_fraction": 0.5,
                },
                "n_samples": 91,
            }
        ),
        encoding="utf-8",
    )
    return p


def _space(requests_mock, probs, sha=SHA, event="complete"):
    requests_mock.post(f"{SPACE}/gradio_api/call/predict", json={"event_id": "e1"})
    payload = json.dumps({"probs": encode_array(probs), "checkpoint_sha256": sha, "device": "cpu"})
    body = f"event: {event}\ndata: {json.dumps([payload])}\n\n"
    return requests_mock.get(f"{SPACE}/gradio_api/call/predict/e1", text=body)


def test_codec_round_trip_keeps_values_and_shape():
    x = np.random.default_rng(0).random((IN_CHANNELS, 7, 9), dtype=np.float32)
    assert np.array_equal(decode_array(encode_array(x)), x)


def test_remote_model_has_the_local_preview_interface(report):
    m = RemoteUNetPreviewModel(SPACE, str(report))
    assert m.name == "unet-resnet50-preview"
    assert (m.version, m.threshold, m.approval_status, m.test_samples) == (
        "unet-ssl4eo-v1",
        0.35,
        "pending_client_review",
        91,
    )
    assert m.test_metrics["f1"] == 0.73


def test_predict_proba_sends_the_stack_and_returns_the_space_probabilities(requests_mock, report):
    x = np.zeros((IN_CHANNELS, 5, 6), dtype=np.float32)
    probs = np.linspace(0, 1, 30, dtype=np.float32).reshape(5, 6)
    _space(requests_mock, probs)
    out = RemoteUNetPreviewModel(SPACE, str(report)).predict_proba(x)
    assert out.dtype == np.float32 and out.shape == (5, 6)
    assert np.allclose(out, probs)
    sent = requests_mock.request_history[0].json()["data"][0]
    assert decode_array(sent).shape == (IN_CHANNELS, 5, 6)


@pytest.mark.parametrize(
    "bad",
    [
        {"sha": "00" * 32},  # the Space serves a different checkpoint than the report describes
        {"event": "error"},  # the Space raised
    ],
)
def test_space_mismatch_or_error_is_model_unavailable(requests_mock, report, bad):
    x = np.zeros((IN_CHANNELS, 4, 4), dtype=np.float32)
    _space(requests_mock, np.zeros((4, 4), dtype=np.float32), **bad)
    with pytest.raises(ModelUnavailable):
        RemoteUNetPreviewModel(SPACE, str(report)).predict_proba(x)


def test_wrong_output_shape_is_model_unavailable(requests_mock, report):
    _space(requests_mock, np.zeros((3, 3), dtype=np.float32))
    with pytest.raises(ModelUnavailable):
        RemoteUNetPreviewModel(SPACE, str(report)).predict_proba(
            np.zeros((IN_CHANNELS, 4, 4), dtype=np.float32)
        )


def test_network_failure_is_model_unavailable(requests_mock, report):
    requests_mock.post(f"{SPACE}/gradio_api/call/predict", exc=requests.ConnectionError("down"))
    with pytest.raises(ModelUnavailable):
        RemoteUNetPreviewModel(SPACE, str(report)).predict_proba(
            np.zeros((IN_CHANNELS, 4, 4), dtype=np.float32)
        )


def test_settings_remote_preview(report):
    s = load_settings({**BASE, "ML_PREVIEW_REMOTE_URL": SPACE + "/", "ML_PREVIEW_REPORT": str(report)})
    assert s.ml_preview_remote_url == SPACE
    m = get_preview_model(s)
    assert isinstance(m, RemoteUNetPreviewModel)
    with pytest.raises(ConfigError, match="set together"):
        load_settings({**BASE, "ML_PREVIEW_REMOTE_URL": SPACE})
    with pytest.raises(ConfigError, match="not both"):
        load_settings(
            {
                **BASE,
                "ML_PREVIEW_REMOTE_URL": SPACE,
                "ML_PREVIEW_CHECKPOINT": "c.pt",
                "ML_PREVIEW_REPORT": "r.json",
            }
        )
    with pytest.raises(ConfigError, match="https"):
        load_settings(
            {**BASE, "ML_PREVIEW_REMOTE_URL": "http://insecure.example", "ML_PREVIEW_REPORT": "r.json"}
        )
    with pytest.raises(ConfigError, match="APP_ENV"):
        load_settings(
            {**BASE, "APP_ENV": "test", "ML_PREVIEW_REMOTE_URL": SPACE, "ML_PREVIEW_REPORT": "r.json"}
        )


def test_missing_report_means_no_preview(tmp_path):
    s = load_settings(
        {**BASE, "ML_PREVIEW_REMOTE_URL": SPACE, "ML_PREVIEW_REPORT": str(tmp_path / "missing.json")}
    )
    assert get_preview_model(s) is None  # logged and skipped, never fatal
