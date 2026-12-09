"""Field boundary validation and geodesic area.

Input: GeoJSON Polygon/MultiPolygon (or a Feature wrapping one) in WGS84 lon/lat (RFC 7946).
Area: geodesic on the WGS84 ellipsoid (pyproj.Geod), never planar degrees. PostGIS is not assumed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from pyproj import CRS, Geod
from shapely import make_valid
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.geometry.polygon import orient
from shapely.validation import explain_validity

GEOD = Geod(ellps="WGS84")
AREA_METHOD = "geodesic-wgs84-pyproj"
MIN_AREA_M2 = 100.0
MAX_AREA_M2 = 100_000_000.0  # 10 000 ha
REVIEW_AREA_M2 = 5_000_000.0  # > 500 ha flagged for human review
MAX_VERTICES = 5000
COORD_DECIMALS = 7  # ~1 cm
ACCEPTED_CRS_NAMES = {
    "urn:ogc:def:crs:OGC:1.3:CRS84",
    "urn:ogc:def:crs:OGC::CRS84",
    "urn:ogc:def:crs:EPSG::4326",
    "EPSG:4326",
}


class GeometryError(ValueError):
    pass


@dataclass
class GeometryResult:
    geojson: dict[str, Any]
    area_m2: float
    bbox: list[float]
    centroid: list[float]
    status: str
    notes: list[str] = field(default_factory=list)
    area_method: str = AREA_METHOD


def geodesic_area_m2(geom: Polygon | MultiPolygon) -> float:
    area, _ = GEOD.geometry_area_perimeter(geom)
    return abs(area)


def _extract_geometry(obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise GeometryError("boundary must be a GeoJSON object")
    if obj.get("type") == "Feature":
        obj = obj.get("geometry")
        if not isinstance(obj, dict):
            raise GeometryError("Feature has no geometry")
    if obj.get("type") == "FeatureCollection":
        raise GeometryError("submit a single Polygon or MultiPolygon, not a FeatureCollection")
    return obj


def _check_crs(obj: dict[str, Any], root: dict[str, Any]) -> None:
    for candidate in (root.get("crs"), obj.get("crs")):
        if not candidate:
            continue
        name = (candidate.get("properties") or {}).get("name") if isinstance(candidate, dict) else None
        if name in ACCEPTED_CRS_NAMES:
            continue
        try:
            ok = name is not None and CRS.from_user_input(name).to_epsg() == 4326
        except Exception:  # noqa: BLE001 - unknown CRS strings are rejected below
            ok = False
        if not ok:
            raise GeometryError(
                "CRS mismatch: boundaries must be WGS84 longitude/latitude (EPSG:4326). Reproject before upload."
            )


def _iter_positions(coords: Any, depth: int):
    if depth == 0:
        yield coords
        return
    if not isinstance(coords, list):
        raise GeometryError("coordinates must be nested arrays")
    for c in coords:
        yield from _iter_positions(c, depth - 1)


def _validate_positions(geom_type: str, coords: Any) -> None:
    depth = 3 if geom_type == "Polygon" else 4
    count = 0
    xs, ys = [], []
    for pos in _iter_positions(coords, depth - 1):
        if not isinstance(pos, list) or len(pos) < 2:
            raise GeometryError("each position must be [longitude, latitude]")
        x, y = pos[0], pos[1]
        if not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (x, y)
        ):
            raise GeometryError("coordinates must be finite numbers")
        xs.append(x)
        ys.append(y)
        count += 1
        if count > MAX_VERTICES:
            raise GeometryError(f"boundary exceeds {MAX_VERTICES} vertices; simplify it")
    if count == 0:
        raise GeometryError("boundary has no coordinates")
    if any(abs(y) > 90 for y in ys) and all(abs(x) <= 90 for x in xs):
        raise GeometryError(
            "coordinates appear to be [latitude, longitude]; GeoJSON requires [longitude, latitude]"
        )
    if any(abs(x) > 180 for x in xs) or any(abs(y) > 90 for y in ys):
        raise GeometryError("coordinates out of range: longitude must be within ±180 and latitude within ±90")
    if max(xs) - min(xs) > 180:
        raise GeometryError("boundaries crossing the antimeridian are not supported")

    rings = [coords] if geom_type == "Polygon" else coords
    for polygon in rings:
        if not isinstance(polygon, list) or not polygon:
            raise GeometryError("polygon must contain at least one ring")
        for ring in polygon:
            if not isinstance(ring, list) or len(ring) < 4:
                raise GeometryError("each ring needs at least 4 positions (closed with the first position)")
            if ring[0][:2] != ring[-1][:2]:
                raise GeometryError("each ring must be closed (first and last positions identical)")


def _round(geom: Polygon | MultiPolygon) -> dict[str, Any]:
    def r(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            return [round(float(c[0]), COORD_DECIMALS), round(float(c[1]), COORD_DECIMALS)]
        return [r(x) for x in c]

    m = mapping(geom)
    return {"type": m["type"], "coordinates": r(m["coordinates"])}


def validate_boundary(raw: Any) -> GeometryResult:
    root = raw if isinstance(raw, dict) else {}
    obj = _extract_geometry(raw)
    geom_type = obj.get("type")
    if geom_type not in {"Polygon", "MultiPolygon"}:
        raise GeometryError("boundary must be a GeoJSON Polygon or MultiPolygon")
    _check_crs(obj, root)
    _validate_positions(geom_type, obj.get("coordinates"))

    try:
        geom = shape({"type": geom_type, "coordinates": obj["coordinates"]})
    except Exception as exc:
        raise GeometryError("boundary geometry could not be parsed") from exc
    notes: list[str] = []
    if not geom.is_valid:
        reason = explain_validity(geom)
        # Repair is NOT applied silently: invalid boundaries are rejected with the reason.
        raise GeometryError(f"invalid geometry: {reason}")
    if geom.is_empty:
        raise GeometryError("boundary is empty")

    if isinstance(geom, Polygon):
        geom = orient(geom, sign=1.0)  # RFC 7946: exterior counter-clockwise
    else:
        geom = MultiPolygon([orient(p, sign=1.0) for p in geom.geoms])

    area = geodesic_area_m2(geom)
    if area < MIN_AREA_M2:
        raise GeometryError(f"field area {area:.0f} m² is below the {MIN_AREA_M2:.0f} m² minimum")
    if area > MAX_AREA_M2:
        raise GeometryError("field area exceeds 10 000 ha; split it into smaller fields")
    status = "valid"
    if area > REVIEW_AREA_M2:
        status = "needs_review"
        notes.append("Large field (> 500 ha): confirm the boundary is a single insured field.")
    if isinstance(geom, MultiPolygon):
        notes.append("Field consists of multiple parts.")

    minx, miny, maxx, maxy = geom.bounds
    c = geom.representative_point() if not geom.centroid.within(geom) else geom.centroid
    return GeometryResult(
        geojson=_round(geom),
        area_m2=round(area, 2),
        bbox=[round(minx, 7), round(miny, 7), round(maxx, 7), round(maxy, 7)],
        centroid=[round(c.x, 6), round(c.y, 6)],
        status=status,
        notes=notes,
    )


def to_shape(geojson: dict[str, Any]) -> Polygon | MultiPolygon:
    geom = shape(geojson)
    if not geom.is_valid:
        geom = make_valid(geom)
    return geom
