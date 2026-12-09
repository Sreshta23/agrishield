"""Damage model interface. Models produce candidate damage evidence, never claim decisions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from ..preprocess import Features


@dataclass
class Prediction:
    damaged: np.ndarray  # bool per pixel (only meaningful where observed & in field)
    damaged_low: np.ndarray  # conservative mask (lower area bound)
    damaged_high: np.ndarray  # liberal mask (upper area bound, excluding unobserved pixels)
    score: np.ndarray  # float32 per-pixel damage score (model-specific scale)
    confidence: float  # 0..1 heuristic or calibrated, see `confidence_kind`
    confidence_kind: str
    parameters: dict[str, Any] = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)


class DamageModel(Protocol):
    name: str
    version: str
    dataset_version: str
    method: str

    def predict(self, pre: Features, post: Features, observed: np.ndarray) -> Prediction: ...


class ModelUnavailable(Exception):
    code = "model_unavailable"
