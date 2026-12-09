"""Flood-water evidence from Sentinel-1 SAR change, reported next to the NDVI rule (works through clouds).

Open water is a smooth, dark radar surface. A pixel counts as flooded when its VV backscatter dropped by at
least VV_DROP_DB between the Sentinel-1 acquisitions matched to the pre- and post-event optical scenes, and
the post-event VV is at most POST_VV_MAX_DB. Both thresholds were chosen on CropDamage-Bench validation flood
events (ml/evaluate_sar_flood.py, docs/13_model_card.md).

Flooded pixels are split by what was there before: standing crop (pre-event NDVI >= 0.35, crop loss) or other
ground (bare, fallow or not observed optically). The layer never changes the official damaged area. The flood
labels used for the thresholds are themselves a Sentinel-1 product (GFM), so agreement is partly circular.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from rasterio.warp import Resampling

from .preprocess import Features, Grid
from .render import MASK_NODATA, _png, _to_wgs84

METHOD = "Sentinel-1 VV change (drop and post level)"
VV_DROP_DB = 1.0
POST_VV_MAX_DB = -15.0
PRE_VEG_MIN_NDVI = 0.35
STANDING_CROP, OTHER = 1, 2
FLOOD_RGBA = {STANDING_CROP: (33, 102, 172, 220), OTHER: (146, 197, 222, 220)}  # dark blue, light blue
DB_RANGE = (-50.0, 15.0)


def _vv(sar: dict | None) -> np.ndarray | None:
    if not sar or "VV" not in sar:
        return None
    vv = np.asarray(sar["VV"], dtype="float32")
    return np.where(np.isfinite(vv) & (vv != 0) & (vv >= DB_RANGE[0]) & (vv <= DB_RANGE[1]), vv, np.nan)


def flood_layers(
    pre_sar: dict | None, post_sar: dict | None, pre: Features, in_field: np.ndarray
) -> np.ndarray | None:
    """uint8 grid: 0 not flooded, 1 flooded standing crop, 2 flooded other ground, 255 no SAR; None if no SAR."""
    pre_vv, post_vv = _vv(pre_sar), _vv(post_sar)
    if pre_vv is None or post_vv is None or pre_vv.shape != in_field.shape or post_vv.shape != in_field.shape:
        return None
    seen = in_field & np.isfinite(pre_vv) & np.isfinite(post_vv)
    with np.errstate(invalid="ignore"):
        flooded = seen & (post_vv - pre_vv <= -VV_DROP_DB) & (post_vv <= POST_VV_MAX_DB)
        crop = pre.valid & (pre.ndvi >= PRE_VEG_MIN_NDVI)
    out = np.full(in_field.shape, MASK_NODATA, dtype="uint8")
    out[seen] = 0
    out[flooded & crop] = STANDING_CROP
    out[flooded & ~crop] = OTHER
    return out


def flood_stats(
    layer: np.ndarray | None, pixel_area_m2: float, sar_days: list[float | None]
) -> dict[str, Any]:
    if layer is None:
        return {"status": "unavailable", "reason": "no Sentinel-1 VV for both dates", "method": METHOD}
    seen = layer != MASK_NODATA
    crop, other = layer == STANDING_CROP, layer == OTHER
    n = int(seen.sum())
    return {
        "status": "ok",
        "method": METHOD,
        "vv_drop_db": VV_DROP_DB,
        "post_vv_max_db": POST_VV_MAX_DB,
        "sar_observed_m2": round(n * pixel_area_m2, 2),
        "flooded_area_m2": round(float((crop | other).sum()) * pixel_area_m2, 2),
        "flooded_standing_crop_m2": round(float(crop.sum()) * pixel_area_m2, 2),
        "flooded_other_m2": round(float(other.sum()) * pixel_area_m2, 2),
        "flooded_fraction_of_observed": round(float((crop | other).sum()) / n, 4) if n else 0.0,
        "sar_days_from_optical": sar_days,
        "interpretation": (
            "Flooded standing crop counts as crop loss. Water on bare or fallow ground (or ground not seen "
            "optically) is shown separately. SAR sees through clouds; wind, wet soil and different orbits can "
            "also change backscatter."
        ),
    }


def flood_preview(layer: np.ndarray, grid: Grid) -> tuple[bytes, list[list[float]]]:
    warped, bounds = _to_wgs84(layer, grid, MASK_NODATA, Resampling.nearest)
    rgba = np.zeros((*warped.shape, 4), dtype="uint8")
    for value, colour in FLOOD_RGBA.items():
        rgba[warped == value] = list(colour)
    return _png(rgba), bounds
