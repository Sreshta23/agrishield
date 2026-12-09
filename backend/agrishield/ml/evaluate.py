"""Build a model evaluation report (the gate that UNetDamageModel.load checks before inference).

The report is produced by this code from held-out predictions; the `approval` block starts as
`pending_client_review` and may only be changed to `approved` by the client's accountable reviewer.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from .metrics import bootstrap_ci, expected_calibration_error, segmentation_metrics, subgroup_metrics


@dataclass
class EvalSample:
    sample_id: str
    region: str
    season: str
    probs: np.ndarray  # predicted damage probability per pixel
    truth: np.ndarray  # labelled damage mask (bool)
    valid: np.ndarray  # pixels with a valid observation and label


def build_report(
    samples: Sequence[EvalSample],
    *,
    threshold: float,
    model_version: str,
    dataset_version: str,
    code_version: str,
    checkpoint_path: str | None = None,
    split: str = "test",
    label_protocol: str = "UNSPECIFIED",
) -> dict:
    if not samples:
        raise ValueError("evaluation requires at least one sample")
    if not 0 < threshold < 1:
        raise ValueError("threshold must be in (0, 1)")
    per_sample, all_p, all_t = [], [], []
    for s in samples:
        m = segmentation_metrics(s.probs >= threshold, s.truth, s.valid)
        per_sample.append(
            {
                "sample_id": s.sample_id,
                "region": s.region,
                "season": s.season,
                "tp": m.tp,
                "fp": m.fp,
                "fn": m.fn,
                "iou": m.iou,
                "area_error_fraction": m.area_error_fraction,
            }
        )
        all_p.append(s.probs[s.valid])
        all_t.append(s.truth[s.valid])
    probs, truth = np.concatenate(all_p), np.concatenate(all_t)
    overall = segmentation_metrics(probs >= threshold, truth)
    ious = [x["iou"] for x in per_sample if x["iou"] is not None]
    report = {
        "report_type": "agrishield.model_evaluation/1",
        "generated_at": datetime.now(UTC).isoformat(),
        "model_name": "unet-resnet50",
        "model_version": model_version,
        "dataset_version": dataset_version,
        "code_version": code_version,
        "split": split,
        "label_protocol": label_protocol,
        "threshold": threshold,
        "n_samples": len(samples),
        "n_valid_pixels": int(truth.size),
        "positive_pixel_fraction": round(float(truth.mean()), 6) if truth.size else None,
        "overall": overall.as_dict(),
        "per_sample_iou_mean": round(float(np.mean(ious)), 6) if ious else None,
        "per_sample_iou_ci95": list(bootstrap_ci(ious)) if ious else None,
        "calibration_ece": expected_calibration_error(probs, truth) if probs.size else None,
        "by_region": subgroup_metrics(per_sample, "region"),
        "by_season": subgroup_metrics(per_sample, "season"),
        "limitations": [
            "Metrics apply only to the regions, seasons, crops and sensors present in this evaluation split.",
            "Small subgroups have wide uncertainty; check n_samples before relying on a subgroup figure.",
        ],
        "approval": {"status": "pending_client_review", "approved_by": None, "approved_at": None},
    }
    if checkpoint_path:
        report["checkpoint_sha256"] = hashlib.sha256(Path(checkpoint_path).read_bytes()).hexdigest()
    small = [k for k, v in {**report["by_region"], **report["by_season"]}.items() if v["n_samples"] < 30]
    if small:
        report["limitations"].append(f"Subgroups with fewer than 30 samples: {', '.join(sorted(small))}.")
    return report


def write_report(report: dict, path: str) -> None:
    Path(path).write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
