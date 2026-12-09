"""Google Earth Engine imagery provider: Sentinel-2 L2A (optical) plus Sentinel-1 GRD (SAR).

Search lists Sentinel-2 surface-reflectance scenes (COPERNICUS/S2_SR_HARMONIZED) over the field. Fetch
downloads B03, B04, B08, B11, B12 and the SCL cloud mask on a 10 m UTM grid around the field with
``ee.data.computePixels``, then adds the Sentinel-1 IW GRD acquisition (COPERNICUS/S1_GRD, VV and VH in dB)
closest in time to the optical scene, on the same grid. SAR is optional: if none is found the assessment
runs on optical data and says so.

All Earth Engine calls go through ``EarthEngineClient`` so the provider logic can be tested without network
access; the real client needs ``earthengine-api`` (optional extra ``gee``) and an authorised Cloud project.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

import numpy as np
from affine import Affine
from shapely.geometry import shape

from .base import (
    NoImageryError,
    ProviderPermanentError,
    ProviderQuotaError,
    ProviderTransientError,
    SceneData,
    SceneRef,
)
from .fixture import utm_crs_for

S2_COLLECTION = "COPERNICUS/S2_SR_HARMONIZED"
S1_COLLECTION = "COPERNICUS/S1_GRD"
S2_BANDS = {"B03": "B3", "B04": "B4", "B08": "B8", "B11": "B11", "B12": "B12"}
S2_SCALE = 10_000.0  # L2A digital numbers -> surface reflectance (harmonized collection has no offset)
PIXEL_M = 10.0
MARGIN_M = 100.0  # imagery margin around the field so edge pixels are complete
MAX_PIXELS = 2048  # per side; a 10 000 ha field is ~1 000 px across
SAR_MAX_DAYS = 12  # Sentinel-1 revisit; nearest acquisition within this many days of the optical scene
MAX_SCENES = 50


class EarthEngineClient(Protocol):
    def list_s2(self, aoi: dict[str, Any], start: date, end: date, max_cloud_pct: float) -> list[dict]: ...

    def nearest_s1(self, aoi: dict[str, Any], when: datetime, max_days: int) -> dict | None: ...

    def pixels(self, image_id: str, bands: list[str], grid: dict[str, Any]) -> dict[str, np.ndarray]: ...


def _grid_for(aoi: dict[str, Any]) -> tuple[Any, Affine, tuple[int, int]]:
    """A 10 m UTM grid snapped to whole pixels, covering the field plus a margin."""
    from pyproj import Transformer

    geom = shape(aoi)
    crs = utm_crs_for(geom.centroid.x, geom.centroid.y)
    to_utm = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    xs, ys = to_utm.transform(*zip(*geom.envelope.exterior.coords, strict=True))
    left = math.floor((min(xs) - MARGIN_M) / PIXEL_M) * PIXEL_M
    top = math.ceil((max(ys) + MARGIN_M) / PIXEL_M) * PIXEL_M
    width = math.ceil((max(xs) + MARGIN_M - left) / PIXEL_M)
    height = math.ceil((top - (min(ys) - MARGIN_M)) / PIXEL_M)
    if width > MAX_PIXELS or height > MAX_PIXELS:
        raise ProviderPermanentError("field is too large for a single imagery request", code="aoi_too_large")
    return crs, Affine(PIXEL_M, 0, left, 0, -PIXEL_M, top), (height, width)


def _grid_request(crs, transform: Affine, shape_hw: tuple[int, int]) -> dict[str, Any]:
    return {
        "crsCode": crs.to_string(),
        "affineTransform": {
            "scaleX": transform.a,
            "shearX": transform.b,
            "translateX": transform.c,
            "shearY": transform.d,
            "scaleY": transform.e,
            "translateY": transform.f,
        },
        "dimensions": {"width": shape_hw[1], "height": shape_hw[0]},
    }


class EarthEngineImageryProvider:
    name = "google-earth-engine"
    synthetic = False
    terms = (
        "Contains modified Copernicus Sentinel data, accessed through Google Earth Engine under the Earth "
        "Engine terms of service and the Copernicus open data licence."
    )

    def __init__(self, client: EarthEngineClient):
        self.client = client

    def search(self, aoi: dict[str, Any], start: date, end: date, max_cloud_pct: float) -> list[SceneRef]:
        rows = self.client.list_s2(aoi, start, end, max_cloud_pct)[:MAX_SCENES]
        return [
            SceneRef(
                provider=self.name,
                platform=str(r.get("SPACECRAFT_NAME") or "Sentinel-2").lower(),
                source_id=str(r["id"]),
                acquired_at=datetime.fromtimestamp(int(r["system:time_start"]) / 1000, tz=UTC),
                cloud_cover_pct=float(r["CLOUDY_PIXEL_PERCENTAGE"])
                if r.get("CLOUDY_PIXEL_PERCENTAGE") is not None
                else None,
                processing_baseline=str(r.get("PROCESSING_BASELINE") or "") or None,
                metadata={
                    "collection": S2_COLLECTION,
                    "mgrs_tile": r.get("MGRS_TILE"),
                    "product_id": r.get("PRODUCT_ID"),
                },
            )
            for r in rows
        ]

    def fetch(self, ref: SceneRef, aoi: dict[str, Any]) -> SceneData:
        crs, transform, shape_hw = _grid_for(aoi)
        grid = _grid_request(crs, transform, shape_hw)
        raw = self.client.pixels(ref.source_id, [*S2_BANDS.values(), "SCL"], grid)
        bands = {}
        for ours, theirs in S2_BANDS.items():
            arr = raw[theirs].astype("float32")
            bands[ours] = np.where(arr > 0, arr / S2_SCALE, np.nan).astype("float32")  # 0 = no data
        scl = raw["SCL"].astype("uint8")
        notes = [
            f"Sentinel-2 L2A {ref.source_id} from {S2_COLLECTION}, resampled by Earth Engine to 10 m UTM"
        ]
        sar, sar_ref = None, None
        try:
            s1 = self.client.nearest_s1(aoi, ref.acquired_at, SAR_MAX_DAYS)
        except ProviderTransientError:
            s1 = None
            notes.append("Sentinel-1 search failed temporarily; SAR omitted.")
        if s1 is not None:
            px = self.client.pixels(str(s1["id"]), ["VV", "VH"], grid)
            sar = {
                k: np.where(np.isfinite(px[k]) & (px[k] != 0), px[k], np.nan).astype("float32")
                for k in ("VV", "VH")
            }
            when = datetime.fromtimestamp(int(s1["system:time_start"]) / 1000, tz=UTC)
            sar_ref = SceneRef(
                provider=self.name,
                platform=f"sentinel-1{str(s1.get('platform_number') or '').lower()}",
                source_id=str(s1["id"]),
                acquired_at=when,
                cloud_cover_pct=None,
                processing_baseline=None,
                metadata={
                    "collection": S1_COLLECTION,
                    "orbit_pass": s1.get("orbitProperties_pass"),
                    "relative_orbit": s1.get("relativeOrbitNumber_start"),
                    "days_from_optical": round(abs((when - ref.acquired_at).total_seconds()) / 86_400, 1),
                },
            )
            notes.append(f"Sentinel-1 GRD {s1['id']} (VV/VH dB) added on the same grid.")
        else:
            notes.append(f"No Sentinel-1 acquisition within {SAR_MAX_DAYS} days; optical only.")
        return SceneData(
            ref=ref, crs=crs, transform=transform, bands=bands, scl=scl, notes=notes, sar=sar, sar_ref=sar_ref
        )


def _classify(exc: Exception) -> Exception:
    msg = str(exc).lower()
    if "quota" in msg or "too many" in msg or "rate" in msg:
        return ProviderQuotaError(f"Earth Engine quota: {exc}")
    if "timed out" in msg or "deadline" in msg or "unavailable" in msg or "connection" in msg:
        return ProviderTransientError(f"Earth Engine unavailable: {exc}")
    if "not found" in msg or "does not exist" in msg:
        return NoImageryError(f"Earth Engine asset missing: {exc}")
    return ProviderPermanentError(f"Earth Engine request rejected: {exc}")


class LiveEarthEngineClient:
    """The real client. Credentials: ``earthengine authenticate`` locally, or a service-account key file."""

    def __init__(self, project: str, service_account_key: str | None = None):
        import ee

        try:
            if service_account_key:
                creds = ee.ServiceAccountCredentials(None, key_file=service_account_key)
                ee.Initialize(creds, project=project)
            else:
                ee.Initialize(project=project)
        except Exception as exc:
            raise ProviderPermanentError(
                f"Earth Engine could not be initialised for project '{project}': {exc}",
                code="provider_not_configured",
            ) from exc
        self.ee = ee

    def _call(self, fn):
        try:
            return fn()
        except self.ee.EEException as exc:
            raise _classify(exc) from exc
        except OSError as exc:
            raise ProviderTransientError(f"Earth Engine network error: {exc}") from exc

    def list_s2(self, aoi, start, end, max_cloud_pct):
        ee = self.ee
        col = (
            ee.ImageCollection(S2_COLLECTION)
            .filterBounds(ee.Geometry(aoi))
            .filterDate(start.isoformat(), (end + timedelta(days=1)).isoformat())
            .filter(ee.Filter.lte("CLOUDY_PIXEL_PERCENTAGE", max_cloud_pct))
            .sort("system:time_start")
            .limit(MAX_SCENES)
        )
        keys = [
            "system:time_start",
            "CLOUDY_PIXEL_PERCENTAGE",
            "PROCESSING_BASELINE",
            "SPACECRAFT_NAME",
            "MGRS_TILE",
            "PRODUCT_ID",
        ]
        info = self._call(
            lambda: col.map(lambda im: ee.Feature(None, im.toDictionary(keys)).set("id", im.id())).getInfo()
        )
        return [
            {**f["properties"], "id": f"{S2_COLLECTION}/{f['properties']['id']}"} for f in info["features"]
        ]

    def nearest_s1(self, aoi, when, max_days):
        ee = self.ee
        t = ee.Date(when.isoformat())
        col = (
            ee.ImageCollection(S1_COLLECTION)
            .filterBounds(ee.Geometry(aoi))
            .filterDate(t.advance(-max_days, "day"), t.advance(max_days, "day"))
            .filter(ee.Filter.eq("instrumentMode", "IW"))
            .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VV"))
            .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VH"))
            .map(lambda im: im.set("dt", ee.Number(im.get("system:time_start")).subtract(t.millis()).abs()))
            .sort("dt")
        )
        keys = ["system:time_start", "orbitProperties_pass", "relativeOrbitNumber_start", "platform_number"]
        info = self._call(
            lambda: (
                col.limit(1)
                .map(lambda im: ee.Feature(None, im.toDictionary(keys)).set("id", im.id()))
                .getInfo()
            )
        )
        if not info["features"]:
            return None
        p = info["features"][0]["properties"]
        return {**p, "id": f"{S1_COLLECTION}/{p['id']}"}

    def pixels(self, image_id, bands, grid):
        ee = self.ee
        image = ee.Image(image_id).select(bands)
        arr = self._call(
            lambda: ee.data.computePixels({"expression": image, "fileFormat": "NUMPY_NDARRAY", "grid": grid})
        )
        return {b: np.asarray(arr[b], dtype="float32") for b in bands}
