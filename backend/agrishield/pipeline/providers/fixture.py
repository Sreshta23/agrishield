"""Deterministic SYNTHETIC Sentinel-2-like imagery for development and tests.

Outputs are not observations of the real world. Everything produced from this provider is flagged
``synthetic`` in provenance, API responses and reports. Scenarios exercise pipeline failure modes.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import numpy as np
import shapely
from pyproj import Transformer
from rasterio.crs import CRS
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.warp import Resampling, calculate_default_transform, reproject
from shapely.geometry import shape

from .base import NoImageryError, ProviderTransientError, SceneData, SceneRef

RESOLUTION_M = 10.0
MARGIN_M = 60.0
MAX_PIXELS = 1500
REVISIT_DAYS = 5
SCENARIOS = {"damage", "no_damage", "no_imagery", "cloudy", "partial", "transient_error", "crs_mismatch"}


def utm_crs_for(lon: float, lat: float) -> CRS:
    zone = int((lon + 180) // 6) + 1
    return CRS.from_epsg((32600 if lat >= 0 else 32700) + zone)


def _seed(*parts: Any) -> int:
    return int.from_bytes(hashlib.sha256("|".join(map(str, parts)).encode()).digest()[:8], "big")


class FixtureImageryProvider:
    name = "fixture-synthetic"
    synthetic = True
    terms = "Synthetic test data generated locally; no third-party terms apply. Not real evidence."

    def __init__(self, scenario: str = "damage"):
        if scenario not in SCENARIOS:
            raise ValueError("unknown fixture scenario")
        self.scenario = scenario

    # -- search -----------------------------------------------------------------------------------
    def search(self, aoi: dict[str, Any], start: date, end: date, max_cloud_pct: float) -> list[SceneRef]:
        geom = shape(aoi)
        key = tuple(round(v, 5) for v in geom.bounds)
        post_start = getattr(self, "_post_start", None)
        is_post = post_start is not None and start >= post_start
        scenes = []
        day = start
        while day <= end:
            cloud = round(_seed(key, day) % 3000 / 100, 2)  # 0..30 % scene-level
            if self.scenario == "cloudy" and is_post:
                cloud = 34.5
            if cloud <= max_cloud_pct:
                scenes.append(
                    SceneRef(
                        provider=self.name,
                        platform="sentinel-2-synthetic",
                        source_id=f"FIXTURE_S2_{day:%Y%m%d}_{_seed(key) % 10**6:06d}",
                        acquired_at=datetime.combine(day, time(10, 30), tzinfo=UTC),
                        cloud_cover_pct=cloud,
                        processing_baseline="fixture-1",
                        metadata={"scenario": self.scenario, "synthetic": True},
                    )
                )
            day += timedelta(days=REVISIT_DAYS)
        if self.scenario == "no_imagery" and is_post:
            return []
        return scenes

    def mark_post_window(self, start: date) -> None:
        """Tell the fixture which search is the post-event one (scenarios alter only post imagery)."""
        self._post_start = start

    # -- fetch ------------------------------------------------------------------------------------
    def fetch(self, ref: SceneRef, aoi: dict[str, Any]) -> SceneData:
        is_post = ref.acquired_at.date() >= getattr(self, "_post_start", date.max)
        if self.scenario == "transient_error" and is_post:
            raise ProviderTransientError("synthetic provider outage")

        geom = shape(aoi)
        c = geom.centroid
        crs = utm_crs_for(c.x, c.y)
        to_utm = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform
        g_utm = shapely.transform(geom, to_utm, interleaved=False)
        minx, miny, maxx, maxy = g_utm.bounds
        minx, miny = (
            np.floor((minx - MARGIN_M) / RESOLUTION_M) * RESOLUTION_M,
            np.floor((miny - MARGIN_M) / RESOLUTION_M) * RESOLUTION_M,
        )
        maxx, maxy = (
            np.ceil((maxx + MARGIN_M) / RESOLUTION_M) * RESOLUTION_M,
            np.ceil((maxy + MARGIN_M) / RESOLUTION_M) * RESOLUTION_M,
        )
        width = int(np.rint((maxx - minx) / RESOLUTION_M))
        height = int(np.rint((maxy - miny) / RESOLUTION_M))
        if width > MAX_PIXELS or height > MAX_PIXELS:
            raise NoImageryError("field too large for the fixture provider", code="aoi_too_large")
        transform = from_origin(minx, maxy, RESOLUTION_M, RESOLUTION_M)

        rng = np.random.default_rng(_seed(ref.source_id, width, height))
        noise = rng.normal(0, 0.01, size=(height, width)).astype("float32")
        red = np.full((height, width), 0.05, dtype="float32") + noise * 0.5
        nir = np.full((height, width), 0.40, dtype="float32") + noise
        green = np.full((height, width), 0.07, dtype="float32") + noise * 0.3
        swir = np.full((height, width), 0.18, dtype="float32") + noise * 0.5
        scl = np.full((height, width), 4, dtype="uint8")  # vegetation

        rows, cols = np.mgrid[0:height, 0:width]
        field_px = ~geometry_mask([g_utm.__geo_interface__], (height, width), transform)
        fr, fc = np.nonzero(field_px)
        if is_post and fr.size:
            cy, cx = fr.mean(), fc.mean()
            ry, rx = max(np.ptp(fr), 1) * 0.35, max(np.ptp(fc), 1) * 0.35
            ellipse = ((rows - cy) / ry) ** 2 + ((cols - cx + rx * 0.4) / rx) ** 2 <= 1.0
            if self.scenario != "no_damage":
                red = np.where(ellipse, 0.12 + noise * 0.5, red).astype("float32")
                nir = np.where(ellipse, 0.20 + noise, nir).astype("float32")
                swir = np.where(ellipse, 0.10 + noise * 0.5, swir).astype("float32")
            if self.scenario == "cloudy":
                scl = np.where(field_px & (cols < fc.min() + max(np.ptp(fc), 1) * 0.8), 9, scl).astype(
                    "uint8"
                )
            if self.scenario == "partial":
                swath = cols > fc.min() + max(np.ptp(fc), 1) * 0.65
                scl = np.where(swath, 0, scl).astype("uint8")
                for band in (red, nir, green, swir):
                    band[swath] = np.nan
            else:
                # a small cloud outside the damage area exercises masking
                cloud = ((rows - (fr.min() + 2)) ** 2 + (cols - (fc.max() - 2)) ** 2) <= 4
                scl = np.where(cloud, 9, scl).astype("uint8")

        scene = SceneData(
            ref=ref,
            crs=crs,
            transform=transform,
            bands={"B03": green, "B04": red, "B08": nir, "B11": swir},
            scl=scl,
        )
        if self.scenario == "crs_mismatch" and is_post:
            scene = _to_web_mercator(scene)
        return scene


def _to_web_mercator(scene: SceneData) -> SceneData:
    """Deliver the post scene in EPSG:3857 to exercise alignment (reprojection) downstream."""
    dst_crs = CRS.from_epsg(3857)
    h, w = scene.shape
    left = scene.transform.c
    top = scene.transform.f
    right = left + w * scene.transform.a
    bottom = top + h * scene.transform.e
    dst_transform, dw, dh = calculate_default_transform(scene.crs, dst_crs, w, h, left, bottom, right, top)
    out = {}
    for name, arr in scene.bands.items():
        dst = np.full((dh, dw), np.nan, dtype="float32")
        reproject(
            arr,
            dst,
            src_transform=scene.transform,
            src_crs=scene.crs,
            dst_transform=dst_transform,
            dst_crs=dst_crs,
            resampling=Resampling.bilinear,
            src_nodata=np.nan,
            dst_nodata=np.nan,
        )
        out[name] = dst
    scl = np.zeros((dh, dw), dtype="uint8")
    reproject(
        scene.scl,
        scl,
        src_transform=scene.transform,
        src_crs=scene.crs,
        dst_transform=dst_transform,
        dst_crs=dst_crs,
        resampling=Resampling.nearest,
        src_nodata=0,
        dst_nodata=0,
    )
    return SceneData(
        ref=scene.ref,
        crs=dst_crs,
        transform=dst_transform,
        bands=out,
        scl=scl,
        notes=["delivered in EPSG:3857"],
    )
