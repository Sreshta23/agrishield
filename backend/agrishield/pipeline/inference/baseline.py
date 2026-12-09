"""Transparent spectral-change baseline (NOT a trained model).

A pixel is a damage candidate when it was vegetated before the event (pre NDVI >= 0.35) and its NDVI
dropped by at least 0.20. Area bounds come from a ±0.05 threshold sensitivity analysis. Confidence is a
heuristic, uncalibrated score combining observed coverage and how many pixels lie near the threshold.
It has not been validated against labelled field data; see docs/13_model_card.md.
"""

from __future__ import annotations

import numpy as np

from ..preprocess import Features
from .base import Prediction

PRE_VEG_MIN_NDVI = 0.35
DROP_THRESHOLD = 0.20
SENSITIVITY = 0.05
MAX_HEURISTIC_CONFIDENCE = 0.8


class SpectralChangeBaseline:
    name = "spectral-change-baseline"
    version = "1.0.0"
    dataset_version = "none (rule-based, unvalidated)"
    method = "ndvi-differencing-threshold"

    def predict(self, pre: Features, post: Features, observed: np.ndarray) -> Prediction:
        with np.errstate(invalid="ignore"):
            drop = (pre.ndvi - post.ndvi).astype("float32")
            vegetated = pre.ndvi >= PRE_VEG_MIN_NDVI
            base = observed & vegetated & np.isfinite(drop)
            damaged = base & (drop >= DROP_THRESHOLD)
            low = base & (drop >= DROP_THRESHOLD + SENSITIVITY)
            high = base & (drop >= DROP_THRESHOLD - SENSITIVITY)
            near = base & (np.abs(drop - DROP_THRESHOLD) < SENSITIVITY)

        n_obs = int(observed.sum())
        ambiguity = float(near.sum()) / n_obs if n_obs else 1.0
        confidence = max(0.0, min(MAX_HEURISTIC_CONFIDENCE, MAX_HEURISTIC_CONFIDENCE * (1.0 - ambiguity)))
        limitations = [
            "Rule-based spectral-change baseline; not a trained or field-validated model.",
            "NDVI decline can also result from harvest, senescence, irrigation changes or misregistration.",
            "Confidence is a heuristic score, not a calibrated probability.",
        ]
        not_vegetated = observed & ~vegetated
        if n_obs and not_vegetated.sum() / n_obs > 0.3:
            limitations.append("More than 30% of observed field pixels were not vegetated before the event.")
        return Prediction(
            damaged=damaged,
            damaged_low=low,
            damaged_high=high,
            score=np.where(observed, drop, np.nan).astype("float32"),
            confidence=round(confidence, 3),
            confidence_kind="heuristic_uncalibrated",
            parameters={
                "pre_vegetation_min_ndvi": PRE_VEG_MIN_NDVI,
                "ndvi_drop_threshold": DROP_THRESHOLD,
                "threshold_sensitivity": SENSITIVITY,
            },
            limitations=limitations,
        )
