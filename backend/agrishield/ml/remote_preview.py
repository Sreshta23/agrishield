"""The EXPERIMENTAL U-Net preview served by a Hugging Face Space (ML_PREVIEW_REMOTE_URL).

Same interface as ``UNetPreviewModel`` but without torch on this host: the worker sends the sanitized
[10, H, W] input stack, the Space runs the network (GPU when its quota allows, CPU otherwise) and returns the
damage probabilities. The Space reports the SHA-256 of the checkpoint it serves; a mismatch with the local
evaluation report is refused. Every failure is ``ModelUnavailable``, so the assessment carries on without it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import requests

from ..pipeline.inference.base import ModelUnavailable
from .codec import decode_array, encode_array

API = "predict"


class RemoteUNetPreviewModel:
    name = "unet-resnet50-preview"

    def __init__(self, space_url: str, evaluation_report: str, timeout_s: float = 240.0):
        report = json.loads(Path(evaluation_report).read_text(encoding="utf-8"))
        if not 0 < float(report.get("threshold", 0)) < 1:
            raise ModelUnavailable("preview evaluation report has no valid threshold")
        self.space_url = space_url.rstrip("/")
        self.expected_sha256 = str(report.get("checkpoint_sha256") or "")
        self.version = str(report.get("model_version", "unknown"))
        self.dataset_version = str(report.get("dataset_version", "unknown"))
        self.threshold = float(report["threshold"])
        self.approval_status = str((report.get("approval") or {}).get("status", "unknown"))
        overall = report.get("overall") or {}
        self.test_metrics = {
            k: overall.get(k) for k in ("precision", "recall", "f1", "iou", "area_error_fraction")
        }
        self.test_samples = int(report.get("n_samples") or 0)
        self.timeout_s = timeout_s
        self.last_device: str | None = None

    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        """x: sanitized [10, H, W] stack -> damage probability [H, W] (float32)."""
        deadline = time.monotonic() + self.timeout_s
        try:
            start = requests.post(
                f"{self.space_url}/gradio_api/call/{API}",
                json={"data": [encode_array(x.astype("float32"))]},
                timeout=30,
            )
            start.raise_for_status()
            event_id = start.json()["event_id"]
            # A sleeping Space can take a minute or two to wake; the stream stays open until the result.
            with requests.get(
                f"{self.space_url}/gradio_api/call/{API}/{event_id}",
                stream=True,
                timeout=(30, max(30.0, deadline - time.monotonic())),
            ) as stream:
                stream.raise_for_status()
                result = _read_result(stream.iter_lines(decode_unicode=True), deadline)
        except (requests.RequestException, KeyError, ValueError) as exc:
            raise ModelUnavailable(f"U-Net Space call failed: {type(exc).__name__}") from exc

        if result.get("checkpoint_sha256") != self.expected_sha256:
            raise ModelUnavailable(
                "the U-Net Space serves a checkpoint that does not match the evaluation report"
            )
        try:
            probs = decode_array(result["probs"]).astype("float32")
        except (KeyError, ValueError, OSError) as exc:
            raise ModelUnavailable("the U-Net Space returned an unreadable result") from exc
        if probs.shape != x.shape[1:]:
            raise ModelUnavailable(f"the U-Net Space returned shape {probs.shape}, expected {x.shape[1:]}")
        self.last_device = str(result.get("device") or "unknown")
        return probs


def _read_result(lines, deadline: float) -> dict:
    """Parse Gradio's server-sent events until 'complete' (result) or 'error'."""
    event = None
    for line in lines:
        if time.monotonic() > deadline:
            raise ModelUnavailable("the U-Net Space did not answer in time")
        if not line:
            continue
        if line.startswith("event:"):
            event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            if event == "error":
                raise ModelUnavailable("the U-Net Space reported an error")
            if event == "complete":
                data = json.loads(line.split(":", 1)[1].strip())
                return json.loads(data[0])
    raise ModelUnavailable("the U-Net Space closed the stream without a result")
