"""Alignment, masking and spectral features for Sentinel-2-like scenes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import shapely
from affine import Affine
from pyproj import Transformer
from rasterio.crs import CRS
from rasterio.features import geometry_mask
from rasterio.warp import Resampling, reproject
from shapely.geometry import shape

from .providers.base import SCL_INVALID, SceneData


@dataclass
class Features:
    ndvi: np.ndarray
    ndmi: np.ndarray
    ndwi: np.ndarray
    valid: np.ndarray  # bool: observed, cloud/shadow-free, finite
    nbr: np.ndarray | None = None  # (B08 - B12) / (B08 + B12), only when the provider supplies B12


@dataclass
class Grid:
    crs: CRS
    transform: Affine
    shape: tuple[int, int]

    @property
    def pixel_area_m2(self) -> float:
        if not self.crs.is_projected:
            raise ValueError("pixel area requires a projected CRS in metres")
        units = (self.crs.linear_units or "").lower()
        if units not in {"metre", "meter", "m"}:
            raise ValueError("projected CRS must use metres")
        return abs(self.transform.a * self.transform.e)


def _ratio(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        denom = a + b
        out = np.where(np.abs(denom) > 1e-6, (a - b) / denom, np.nan)
    return out.astype("float32")


def compute_features(scene: SceneData) -> Features:
    b = scene.bands
    ndvi = _ratio(b["B08"], b["B04"])
    ndmi = _ratio(b["B08"], b["B11"])
    ndwi = _ratio(b["B03"], b["B08"])
    valid = np.isfinite(ndvi) & np.isfinite(ndmi)
    if scene.scl is not None:
        valid &= ~np.isin(scene.scl, list(SCL_INVALID))
    # Physically implausible reflectance is treated as invalid rather than trusted.
    for arr in b.values():
        valid &= np.isfinite(arr) & (arr >= -0.05) & (arr <= 1.5)
    nbr = _ratio(b["B08"], b["B12"]) if "B12" in b else None
    return Features(ndvi=ndvi, ndmi=ndmi, ndwi=ndwi, valid=valid, nbr=nbr)


def align_to(scene: SceneData, grid: Grid) -> tuple[SceneData, dict[str, Any]]:
    """Resample ``scene`` onto ``grid``. Reflectance: bilinear; classification: nearest."""
    if scene.crs == grid.crs and scene.transform == grid.transform and scene.shape == grid.shape:
        return scene, {"reprojected": False}
    bands = {}
    for name, arr in scene.bands.items():
        dst = np.full(grid.shape, np.nan, dtype="float32")
        reproject(
            arr,
            dst,
            src_transform=scene.transform,
            src_crs=scene.crs,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            resampling=Resampling.bilinear,
            src_nodata=np.nan,
            dst_nodata=np.nan,
        )
        bands[name] = dst
    sar = None
    if scene.sar is not None:
        sar = {}
        for name, arr in scene.sar.items():
            dst = np.full(grid.shape, np.nan, dtype="float32")
            reproject(
                arr.astype("float32"),
                dst,
                src_transform=scene.transform,
                src_crs=scene.crs,
                dst_transform=grid.transform,
                dst_crs=grid.crs,
                resampling=Resampling.bilinear,
                src_nodata=np.nan,
                dst_nodata=np.nan,
            )
            sar[name] = dst
    scl = None
    if scene.scl is not None:
        scl = np.zeros(grid.shape, dtype="uint8")
        reproject(
            scene.scl,
            scl,
            src_transform=scene.transform,
            src_crs=scene.crs,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            resampling=Resampling.nearest,
            src_nodata=0,
            dst_nodata=0,
        )
    info = {
        "reprojected": True,
        "from_crs": scene.crs.to_string(),
        "to_crs": grid.crs.to_string(),
        "resampling": {"reflectance": "bilinear", "classification": "nearest"},
    }
    return SceneData(
        ref=scene.ref,
        crs=grid.crs,
        transform=grid.transform,
        bands=bands,
        scl=scl,
        notes=[*scene.notes, "aligned to reference grid"],
        sar=sar,
        sar_ref=scene.sar_ref,
    ), info


def field_mask(boundary: dict[str, Any], grid: Grid) -> np.ndarray:
    """Boolean mask of pixels whose centre lies inside the field boundary (WGS84 GeoJSON)."""
    to_grid = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True).transform
    geom = shapely.transform(shape(boundary), to_grid, interleaved=False)
    return ~geometry_mask([geom.__geo_interface__], grid.shape, grid.transform)
