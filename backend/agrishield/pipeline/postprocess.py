"""Damage-mask post-processing with OpenCV: morphological cleanup and small-patch removal.

Pixel-wise change detection produces isolated "salt" pixels (sensor noise, misregistration at field edges)
and pinholes inside damaged areas. A morphological opening removes the former, a closing fills the latter,
and connected components smaller than ``min_pixels`` are dropped. Cleanup never adds damage outside the
pixels that were observed, so unobserved (cloudy) pixels stay unobserved.
"""

from __future__ import annotations

import cv2
import numpy as np

DEFAULT_KERNEL = 3  # 3 x 3 px = 30 m at Sentinel-2 resolution
DEFAULT_MIN_PIXELS = 4  # 400 m^2 at 10 m pixels


def clean_mask(
    mask: np.ndarray,
    observed: np.ndarray,
    kernel: int = DEFAULT_KERNEL,
    min_pixels: int = DEFAULT_MIN_PIXELS,
) -> np.ndarray:
    """Return a cleaned boolean mask (subset of ``observed``)."""
    if mask.shape != observed.shape:
        raise ValueError("mask and observed must have the same shape")
    m = (mask & observed).astype("uint8")
    if kernel > 1:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel, kernel))
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, k)
    if min_pixels > 1:
        _, labels, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        small = np.flatnonzero(stats[:, cv2.CC_STAT_AREA] < min_pixels)
        small = small[small != 0]  # label 0 is background
        if small.size:
            m[np.isin(labels, small)] = 0
    return m.astype(bool) & observed


def damage_zones(mask: np.ndarray, grid, max_zones: int = 50) -> tuple[dict, dict]:
    """Group damaged pixels into zones (8-connected components) and trace their outlines with OpenCV.

    Returns (summary stats, GeoJSON FeatureCollection in WGS84 with the ``max_zones`` largest zones).
    Zone areas are exact pixel counts x pixel area; outlines are traced through pixel centres and widened
    by half a pixel, and interior holes are not drawn, so outlines are for display and field visits only.
    """
    import shapely
    from pyproj import Transformer
    from shapely import make_valid
    from shapely.geometry import LineString, Point, Polygon, mapping
    from shapely.ops import unary_union

    m = mask.astype("uint8")
    n, labels, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    pa = grid.pixel_area_m2
    t = grid.transform
    half = abs(t.a) / 2
    areas = stats[1:, cv2.CC_STAT_AREA].astype(float) * pa
    order = np.argsort(areas)[::-1]
    to_wgs84 = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True).transform
    features = []
    for rank, idx in enumerate(order[:max_zones], start=1):
        comp = (labels == idx + 1).astype("uint8")
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        parts = []
        for cnt in contours:
            pts = [(t.c + (c + 0.5) * t.a, t.f + (r + 0.5) * t.e) for c, r in cnt[:, 0, :]]
            if len(pts) == 1:
                parts.append(Point(pts[0]).buffer(half, cap_style="square"))
                continue
            # The ring through pixel centres, widened by half a pixel, covers thin (1 px wide) zones too.
            parts.append(LineString([*pts, pts[0]]).buffer(half, cap_style="square", join_style="mitre"))
            if len(pts) >= 3:
                parts.append(make_valid(Polygon(pts)).buffer(half, join_style="mitre"))
        geom = shapely.transform(unary_union(parts), to_wgs84, interleaved=False).simplify(1e-6)
        features.append(
            {
                "type": "Feature",
                "geometry": mapping(geom),
                "properties": {
                    "zone": rank,
                    "area_m2": round(float(areas[idx]), 1),
                    "area_ha": round(float(areas[idx]) / 10_000, 3),
                    "pixels": int(stats[idx + 1, cv2.CC_STAT_AREA]),
                },
            }
        )
    summary = {
        "zone_count": int(n - 1),
        "largest_zone_m2": round(float(areas.max()), 1) if areas.size else 0.0,
        "mean_zone_m2": round(float(areas.mean()), 1) if areas.size else 0.0,
        "zones_in_geojson": len(features),
        "method": "OpenCV connected components (8-connectivity) and contour tracing",
    }
    return summary, {"type": "FeatureCollection", "features": features}
