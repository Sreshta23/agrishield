"""Deterministic GeoTIFF and preview PNG encoding (no timestamps, so identical inputs => identical bytes)."""

from __future__ import annotations

import io

import numpy as np
from PIL import Image
from rasterio.io import MemoryFile
from rasterio.warp import Resampling, calculate_default_transform, reproject

from .preprocess import Grid

MASK_NODATA = 255  # outside field or unobserved


def geotiff_bytes(arr: np.ndarray, grid: Grid, nodata: float | int, description: str) -> bytes:
    profile = {
        "driver": "GTiff",
        "height": grid.shape[0],
        "width": grid.shape[1],
        "count": 1,
        "dtype": arr.dtype.name,
        "crs": grid.crs,
        "transform": grid.transform,
        "nodata": nodata,
        "compress": "deflate",
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
    }
    with MemoryFile() as mem:
        with mem.open(**profile) as ds:
            ds.write(arr, 1)
            ds.set_band_description(1, description)
        return mem.read()


def _to_wgs84(arr: np.ndarray, grid: Grid, nodata: float, resampling: Resampling):
    h, w = grid.shape
    left, top = grid.transform.c, grid.transform.f
    right, bottom = left + w * grid.transform.a, top + h * grid.transform.e
    dst_transform, dw, dh = calculate_default_transform(grid.crs, "EPSG:4326", w, h, left, bottom, right, top)
    dst = np.full((dh, dw), nodata, dtype=arr.dtype)
    reproject(
        arr,
        dst,
        src_transform=grid.transform,
        src_crs=grid.crs,
        dst_transform=dst_transform,
        dst_crs="EPSG:4326",
        resampling=resampling,
        src_nodata=nodata,
        dst_nodata=nodata,
    )
    west, north = dst_transform.c, dst_transform.f
    east, south = west + dw * dst_transform.a, north + dh * dst_transform.e
    return dst, [[south, west], [north, east]]


def ndvi_preview(ndvi: np.ndarray, grid: Grid) -> tuple[bytes, list[list[float]]]:
    """Brown→yellow→green ramp (perceptually ordered; legend in the UI explains values)."""
    warped, bounds = _to_wgs84(ndvi.astype("float32"), grid, np.nan, Resampling.bilinear)
    v = np.clip((warped + 0.1) / 0.9, 0, 1)
    stops = np.array([[140, 81, 10], [246, 232, 195], [90, 180, 172], [1, 102, 94]], dtype="float32")
    pos = v * (len(stops) - 1)
    i = np.clip(np.floor(np.nan_to_num(pos)).astype(int), 0, len(stops) - 2)
    t = (np.nan_to_num(pos) - i)[..., None]
    rgb = stops[i] * (1 - t) + stops[i + 1] * t
    alpha = np.where(np.isfinite(warped), 255, 0)[..., None]
    return _png(np.concatenate([rgb, alpha], axis=-1).astype("uint8")), bounds


DAMAGE_RGBA = (208, 28, 139, 210)  # magenta: main assessment
AI_PREVIEW_RGBA = (230, 97, 1, 210)  # orange: experimental AI comparison layer


def mask_preview(
    mask: np.ndarray, grid: Grid, damage_rgba: tuple[int, int, int, int] = DAMAGE_RGBA
) -> tuple[bytes, list[list[float]]]:
    """Damage = ``damage_rgba`` (magenta by default), unobserved-in-field = grey hatch, other = transparent."""
    warped, bounds = _to_wgs84(mask.astype("uint8"), grid, MASK_NODATA, Resampling.nearest)
    h, w = warped.shape
    rgba = np.zeros((h, w, 4), dtype="uint8")
    rgba[warped == 1] = list(damage_rgba)
    rows, cols = np.mgrid[0:h, 0:w]
    hatch = ((rows + cols) % 4) < 2
    rgba[(warped == 2) & hatch] = [80, 80, 80, 200]
    return _png(rgba), bounds


def _png(rgba: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgba).save(buf, format="PNG", optimize=False)
    return buf.getvalue()
