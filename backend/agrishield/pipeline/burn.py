"""Burn-scar evidence from the differenced Normalized Burn Ratio (dNBR), reported next to the NDVI rule.

NBR = (B08 - B12) / (B08 + B12); dNBR = NBR_pre - NBR_post. Fire removes leaves (NIR falls) and leaves char
and dry soil (SWIR-2 rises), so dNBR rises. A pixel counts as burnt when dNBR >= DNBR_THRESHOLD and the
post-event surface is not open water (NDWI < 0), because flooding can also lower NBR.

Burnt pixels are split by what was there before the fire:
- standing crop: pre-event NDVI >= 0.35 (the same vegetation test as the official rule) -> crop loss;
- residue / stubble: pre-event NDVI < 0.35, usually a field burnt after harvest -> not standing-crop loss.

This is decision-support evidence. It does not change the official damaged area (the NDVI rule); the
threshold was chosen on CropDamage-Bench validation events whose burn labels themselves come from MODIS /
dNBR products, so its agreement there is a consistency check, not field validation (docs/13_model_card.md).
"""

from __future__ import annotations

from typing import Any

import numpy as np
from rasterio.warp import Resampling

from .preprocess import Features, Grid
from .render import MASK_NODATA, _png, _to_wgs84

METHOD = "dNBR (Sentinel-2 B08/B12) with water guard"
DNBR_THRESHOLD = 0.10  # selected on CropDamage-Bench validation events (ml/evaluate_burn.py, docs 13)
PRE_VEG_MIN_NDVI = 0.35  # same as the official NDVI rule
STANDING_CROP, RESIDUE = 1, 2
BURN_RGBA = {STANDING_CROP: (215, 48, 39, 220), RESIDUE: (253, 174, 97, 220)}  # red, amber


def burn_layers(pre: Features, post: Features, observed: np.ndarray) -> np.ndarray | None:
    """uint8 grid: 0 not burnt, 1 burnt standing crop, 2 burnt residue, 255 unobserved; None without B12."""
    if pre.nbr is None or post.nbr is None:
        return None
    with np.errstate(invalid="ignore"):
        dnbr = pre.nbr - post.nbr
        burnt = observed & np.isfinite(dnbr) & (dnbr >= DNBR_THRESHOLD) & (post.ndwi < 0)
        vegetated = pre.ndvi >= PRE_VEG_MIN_NDVI
    out = np.full(observed.shape, MASK_NODATA, dtype="uint8")
    out[observed] = 0
    out[burnt & vegetated] = STANDING_CROP
    out[burnt & ~vegetated] = RESIDUE
    return out


def burn_stats(
    layer: np.ndarray | None, pre: Features, post: Features, pixel_area_m2: float
) -> dict[str, Any]:
    if layer is None:
        return {
            "status": "unavailable",
            "reason": "the imagery provider did not supply Sentinel-2 SWIR-2 (B12)",
            "method": METHOD,
        }
    crop = layer == STANDING_CROP
    residue = layer == RESIDUE
    observed = layer != MASK_NODATA
    burnt = crop | residue
    with np.errstate(invalid="ignore"):
        dnbr = pre.nbr - post.nbr
    n_obs = int(observed.sum())
    return {
        "status": "ok",
        "method": METHOD,
        "dnbr_threshold": DNBR_THRESHOLD,
        "burnt_area_m2": round(float(burnt.sum()) * pixel_area_m2, 2),
        "burnt_standing_crop_m2": round(float(crop.sum()) * pixel_area_m2, 2),
        "burnt_residue_m2": round(float(residue.sum()) * pixel_area_m2, 2),
        "burnt_fraction_of_observed": round(float(burnt.sum()) / n_obs, 4) if n_obs else 0.0,
        "mean_dnbr_observed": round(float(np.nanmean(dnbr[observed])), 4) if n_obs else None,
        "mean_dnbr_burnt": round(float(np.nanmean(dnbr[burnt])), 4) if burnt.any() else None,
        "interpretation": (
            "Burnt standing crop counts as crop loss. Burnt residue (pre-event NDVI below "
            f"{PRE_VEG_MIN_NDVI}) usually means a field burnt after harvest and is not standing-crop loss."
        ),
    }


def burn_preview(layer: np.ndarray, grid: Grid) -> tuple[bytes, list[list[float]]]:
    warped, bounds = _to_wgs84(layer, grid, MASK_NODATA, Resampling.nearest)
    rgba = np.zeros((*warped.shape, 4), dtype="uint8")
    for value, colour in BURN_RGBA.items():
        rgba[warped == value] = list(colour)
    return _png(rgba), bounds
