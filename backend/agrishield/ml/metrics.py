"""Evaluation metrics for damage segmentation (numpy only; used by training and evaluation reports)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass

import numpy as np


@dataclass
class SegmentationMetrics:
    tp: int
    fp: int
    fn: int
    tn: int
    precision: float | None
    recall: float | None
    f1: float | None
    iou: float | None
    area_error_fraction: float | None  # (predicted - true) / true damaged area

    def as_dict(self) -> dict:
        return asdict(self)


def _safe(n: float, d: float) -> float | None:
    return None if d == 0 else round(n / d, 6)


def segmentation_metrics(
    pred: np.ndarray, truth: np.ndarray, valid: np.ndarray | None = None
) -> SegmentationMetrics:
    pred, truth = pred.astype(bool), truth.astype(bool)
    if valid is None:
        valid = np.ones_like(truth, dtype=bool)
    p, t = pred[valid], truth[valid]
    tp = int(np.sum(p & t))
    fp = int(np.sum(p & ~t))
    fn = int(np.sum(~p & t))
    tn = int(np.sum(~p & ~t))
    precision, recall = _safe(tp, tp + fp), _safe(tp, tp + fn)
    f1 = (
        None
        if precision is None or recall is None or precision + recall == 0
        else round(2 * precision * recall / (precision + recall), 6)
    )
    return SegmentationMetrics(
        tp, fp, fn, tn, precision, recall, f1, _safe(tp, tp + fp + fn), _safe((tp + fp) - (tp + fn), tp + fn)
    )


def expected_calibration_error(probs: np.ndarray, truth: np.ndarray, bins: int = 10) -> float:
    """ECE over equal-width probability bins (lower is better; 0 = perfectly calibrated)."""
    probs, truth = probs.ravel().astype(float), truth.ravel().astype(float)
    if probs.size == 0:
        raise ValueError("no samples")
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(probs, edges[1:-1]), 0, bins - 1)
    ece = 0.0
    for b in range(bins):
        m = idx == b
        if m.any():
            ece += m.mean() * abs(probs[m].mean() - truth[m].mean())
    return round(float(ece), 6)


def bootstrap_ci(
    values: Iterable[float], n_boot: int = 1000, alpha: float = 0.05, seed: int = 0
) -> tuple[float, float]:
    """Percentile bootstrap CI over per-sample (e.g. per-field) metric values."""
    arr = np.asarray([v for v in values if v is not None], dtype=float)
    if arr.size == 0:
        raise ValueError("no values")
    rng = np.random.default_rng(seed)
    means = rng.choice(arr, size=(n_boot, arr.size), replace=True).mean(axis=1)
    return round(float(np.quantile(means, alpha / 2)), 6), round(float(np.quantile(means, 1 - alpha / 2)), 6)


def subgroup_metrics(samples: list[dict], key: str) -> dict[str, dict]:
    """Aggregate per-sample confusion counts by subgroup (region, season, crop, sensor...)."""
    groups: dict[str, dict[str, int]] = {}
    for s in samples:
        g = groups.setdefault(str(s[key]), {"tp": 0, "fp": 0, "fn": 0, "n": 0})
        for k in ("tp", "fp", "fn"):
            g[k] += int(s[k])
        g["n"] += 1
    out = {}
    for name, g in sorted(groups.items()):
        out[name] = {
            "n_samples": g["n"],
            "iou": _safe(g["tp"], g["tp"] + g["fp"] + g["fn"]),
            "recall": _safe(g["tp"], g["tp"] + g["fn"]),
            "precision": _safe(g["tp"], g["tp"] + g["fp"]),
        }
    return out
