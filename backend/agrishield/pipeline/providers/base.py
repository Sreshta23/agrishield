"""Imagery provider interface. Providers return reflectance arrays + metadata with provenance."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol

import numpy as np
from affine import Affine
from rasterio.crs import CRS

# Sentinel-2 L2A Scene Classification (SCL) classes treated as unusable for vegetation analysis.
SCL_INVALID = {0, 1, 3, 8, 9, 10, 11}  # nodata, saturated, cloud shadow, cloud med/high, cirrus, snow


class ProviderError(Exception):
    code = "provider_error"
    transient = False

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        if code:
            self.code = code


class ProviderTransientError(ProviderError):
    code, transient = "provider_unavailable", True


class ProviderQuotaError(ProviderError):
    code, transient = "provider_quota_exceeded", True


class ProviderPermanentError(ProviderError):
    code = "provider_rejected"


class NoImageryError(ProviderError):
    code = "no_eligible_imagery"


@dataclass(frozen=True)
class SceneRef:
    provider: str
    platform: str
    source_id: str
    acquired_at: datetime
    cloud_cover_pct: float | None
    processing_baseline: str | None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SceneData:
    ref: SceneRef
    crs: CRS
    transform: Affine
    bands: dict[str, np.ndarray]  # float32 surface reflectance, keys: B03, B04, B08, B11
    scl: np.ndarray | None  # uint8 scene classification
    notes: list[str] = field(default_factory=list)
    # Optional Sentinel-1 GRD backscatter on the same grid as ``bands``: {"VV": dB, "VH": dB}.
    sar: dict[str, np.ndarray] | None = None
    sar_ref: SceneRef | None = None

    @property
    def shape(self) -> tuple[int, int]:
        return next(iter(self.bands.values())).shape


class ImageryProvider(Protocol):
    name: str
    synthetic: bool
    terms: str

    def search(self, aoi: dict[str, Any], start: date, end: date, max_cloud_pct: float) -> list[SceneRef]: ...

    def fetch(self, ref: SceneRef, aoi: dict[str, Any]) -> SceneData: ...
