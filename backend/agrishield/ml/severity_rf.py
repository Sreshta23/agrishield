"""Random Forest damage-severity classifier (none / low / moderate / high / severe).

Features summarise how a field (or a training patch) changed between the pre- and post-event scenes:
vegetation (NDVI), moisture (NDMI), surface water (NDWI), SWIR reflectance and, when available,
Sentinel-1 SAR backscatter (VV, VH, cross-ratio). The same `field_features` function is used in training
(`train_rf.py`, on CropDamage-Bench patches) and in the assessment pipeline, so inputs cannot drift.

Two variants are trained: ``optical`` (Sentinel-2 only) and ``fusion`` (Sentinel-2 + Sentinel-1). At
inference the fusion model is used when enough SAR pixels are valid, otherwise the optical model.

The output is decision support. Loading checks the bundle's SHA-256 against its evaluation report, and
the report's approval status travels with every prediction.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ..pipeline.inference.base import ModelUnavailable
from .severity import SEVERITY_CLASSES

STATS = ("mean", "std", "p10", "p50", "p90")
OPTICAL_LAYERS = ("pre_ndvi", "post_ndvi", "d_ndvi", "post_ndmi", "d_ndmi", "d_ndwi", "d_b11")
OPTICAL_FRACTIONS = {
    "frac_ndvi_drop_0.2": lambda L: L["d_ndvi"] <= -0.2,
    "frac_ndvi_drop_0.1": lambda L: L["d_ndvi"] <= -0.1,
    "frac_ndmi_drop_0.1": lambda L: L["d_ndmi"] <= -0.1,
    "frac_ndwi_rise_0.1": lambda L: L["d_ndwi"] >= 0.1,
    "frac_pre_vegetated": lambda L: L["pre_ndvi"] >= 0.35,
    "frac_rule_damage": lambda L: (L["pre_ndvi"] >= 0.35) & (L["d_ndvi"] <= -0.2),
}
SAR_LAYERS = ("d_vv", "d_vh", "post_vv", "d_cross_ratio")
SAR_FRACTIONS = {
    "frac_vv_drop_3db": lambda L: L["d_vv"] <= -3.0,  # darkening: open water / flooding
    "frac_vv_rise_3db": lambda L: L["d_vv"] >= 3.0,
    "frac_vh_drop_3db": lambda L: L["d_vh"] <= -3.0,  # loss of volume scattering: biomass loss
}
MIN_SAR_COVERAGE = 0.5  # share of optically valid pixels that must also have valid SAR

OPTICAL_FEATURES = tuple(f"{layer}_{s}" for layer in OPTICAL_LAYERS for s in STATS) + tuple(OPTICAL_FRACTIONS)
SAR_FEATURES = tuple(f"{layer}_{s}" for layer in SAR_LAYERS for s in STATS) + tuple(SAR_FRACTIONS)
FUSION_FEATURES = OPTICAL_FEATURES + SAR_FEATURES
BUNDLE_FORMAT = "agrishield.rf_severity_bundle/1"


def _ratio(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """(a - b) / (a + b), the same normalised difference used by pipeline/preprocess.py."""
    with np.errstate(divide="ignore", invalid="ignore"):
        d = a + b
        return np.where(np.abs(d) > 1e-6, (a - b) / d, np.nan).astype("float32")


def optical_layers(pre: dict[str, np.ndarray], post: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Per-pixel change layers from Sentinel-2 reflectance dicts with B03, B04, B08 and B11."""
    idx = {}
    for when, b in (("pre", pre), ("post", post)):
        idx[f"{when}_ndvi"] = _ratio(b["B08"], b["B04"])
        idx[f"{when}_ndmi"] = _ratio(b["B08"], b["B11"])
        idx[f"{when}_ndwi"] = _ratio(b["B03"], b["B08"])
    return {
        "pre_ndvi": idx["pre_ndvi"],
        "post_ndvi": idx["post_ndvi"],
        "d_ndvi": idx["post_ndvi"] - idx["pre_ndvi"],
        "post_ndmi": idx["post_ndmi"],
        "d_ndmi": idx["post_ndmi"] - idx["pre_ndmi"],
        "d_ndwi": idx["post_ndwi"] - idx["pre_ndwi"],
        "d_b11": (post["B11"] - pre["B11"]).astype("float32"),
    }


def sar_layers(pre_vv, pre_vh, post_vv, post_vh) -> dict[str, np.ndarray]:
    """Per-pixel SAR change layers from backscatter in dB."""
    return {
        "d_vv": (post_vv - pre_vv).astype("float32"),
        "d_vh": (post_vh - pre_vh).astype("float32"),
        "post_vv": np.asarray(post_vv, dtype="float32"),
        "d_cross_ratio": ((post_vh - post_vv) - (pre_vh - pre_vv)).astype("float32"),
    }


def _stats(values: np.ndarray) -> list[float]:
    if values.size == 0:
        return [np.nan] * len(STATS)
    p10, p50, p90 = np.percentile(values, [10, 50, 90])
    return [float(values.mean()), float(values.std()), float(p10), float(p50), float(p90)]


def _summarise(layers, names, fractions, where) -> list[float]:
    finite = where.copy()
    for name in names:
        finite &= np.isfinite(layers[name])
    out: list[float] = []
    for name in names:
        out += _stats(layers[name][finite])
    n = int(finite.sum())
    for fn in fractions.values():
        with np.errstate(invalid="ignore"):
            out.append(float((fn(layers) & finite).sum()) / n if n else np.nan)
    return out


def field_features(
    optical: dict[str, np.ndarray],
    valid: np.ndarray,
    sar: dict[str, np.ndarray] | None = None,
    sar_valid: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Feature vectors for one field/patch: (optical [len(OPTICAL_FEATURES)], fusion or None).

    ``fusion`` is None when SAR is missing or covers less than MIN_SAR_COVERAGE of the valid pixels.
    """
    opt = np.asarray(_summarise(optical, OPTICAL_LAYERS, OPTICAL_FRACTIONS, valid), dtype="float32")
    if sar is None or sar_valid is None:
        return opt, None
    both = valid & sar_valid
    n_valid = int(valid.sum())
    if not n_valid or both.sum() / n_valid < MIN_SAR_COVERAGE:
        return opt, None
    sar_vec = np.asarray(_summarise(sar, SAR_LAYERS, SAR_FRACTIONS, both), dtype="float32")
    return opt, np.concatenate([opt, sar_vec])


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class SeverityModelUnavailable(ModelUnavailable):
    pass


@dataclass
class SeverityPrediction:
    severity: str
    probabilities: dict[str, float]
    variant: str  # "fusion" (S2 + S1) or "optical" (S2 only)

    def as_dict(self) -> dict[str, Any]:
        return {"severity": self.severity, "probabilities": self.probabilities, "variant": self.variant}


class RandomForestSeverityModel:
    name = "random-forest-severity"

    def __init__(self, bundle: dict, report: dict):
        self.models = bundle["models"]
        self.version = str(report.get("model_version", "unknown"))
        self.dataset_version = str(report.get("dataset_version", "unknown"))
        self.approval_status = str((report.get("approval") or {}).get("status", "unknown"))
        self.test_metrics = {
            variant: {
                k: (report.get(variant) or {}).get("test", {}).get(k) for k in ("accuracy", "macro_f1", "qwk")
            }
            for variant in ("optical", "fusion")
        }

    @classmethod
    def load(cls, bundle_path: str, report_path: str) -> RandomForestSeverityModel:
        report = json.loads(Path(report_path).read_text(encoding="utf-8"))
        if sha256_file(bundle_path) != report.get("bundle_sha256"):
            raise SeverityModelUnavailable("RF bundle does not match the checksum in its evaluation report")
        import joblib  # scikit-learn's serializer
        import sklearn

        if report.get("sklearn_version") != sklearn.__version__:
            raise SeverityModelUnavailable(
                f"RF bundle was trained with scikit-learn {report.get('sklearn_version')}, "
                f"runtime has {sklearn.__version__}; retrain or pin the version"
            )
        # Safe to unpickle: the file's SHA-256 matched the report written when it was trained.
        bundle = joblib.load(bundle_path)  # nosec B301
        if bundle.get("format") != BUNDLE_FORMAT:
            raise SeverityModelUnavailable("unknown RF bundle format")
        return cls(bundle, report)

    def predict(self, optical_vec: np.ndarray, fusion_vec: np.ndarray | None) -> SeverityPrediction:
        variant = "fusion" if fusion_vec is not None and "fusion" in self.models else "optical"
        vec = fusion_vec if variant == "fusion" else optical_vec
        if not np.all(np.isfinite(vec)):
            raise SeverityModelUnavailable("not enough valid pixels to compute RF features")
        clf = self.models[variant]
        proba = clf.predict_proba(vec.reshape(1, -1))[0]
        probs = {c: 0.0 for c in SEVERITY_CLASSES}
        for cls_idx, p in zip(clf.classes_, proba, strict=True):
            probs[SEVERITY_CLASSES[int(cls_idx)]] = round(float(p), 4)
        best = max(probs, key=probs.get)
        return SeverityPrediction(best, probs, variant)
