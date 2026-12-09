"""Read field boundaries from GIS files with GeoPandas (zipped Shapefile, GeoJSON, KML, GeoPackage).

Farmers and analysts often already have parcel outlines from land records or GPS walks. This module reads
such a file, reprojects it to WGS84 with GeoPandas, and validates every polygon with the same rules as a
hand-drawn boundary (`services.geometry.validate_boundary`). Nothing is saved: the caller picks one
candidate and registers it through the normal field endpoint.

Uploads are untrusted: size and type are checked first, zip archives must pass the same safety checks as
evidence uploads (paths, entry types, expansion ratio), and files are read from a private temp directory.
"""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from shapely import force_2d, to_geojson
from shapely.geometry import MultiPolygon, Polygon

from .geometry import GeometryError, validate_boundary
from .uploads import UploadRejected, _check_zip

MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_CANDIDATES = 50
MAX_PROPERTIES = 8
FORMATS = {
    ".zip": "ESRI Shapefile (zipped)",
    ".geojson": "GeoJSON",
    ".json": "GeoJSON",
    ".kml": "KML",
    ".gpkg": "GeoPackage",
}


def _sniff_ok(data: bytes, ext: str) -> bool:
    head = data[:256].lstrip()
    if ext == ".zip":
        return data[:4] == b"PK\x03\x04"
    if ext in {".geojson", ".json"}:
        return head[:1] == b"{"
    if ext == ".kml":
        return head[:5] == b"<?xml" or head[:4] == b"<kml"
    if ext == ".gpkg":
        return data[:16] == b"SQLite format 3\x00"
    return False


def _materialise(data: bytes, ext: str, workdir: Path) -> Path:
    if ext != ".zip":
        path = workdir / f"upload{ext}"
        path.write_bytes(data)
        return path
    _check_zip(data)  # raises UploadRejected for unsafe archives
    shp = None
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = PurePosixPath(info.filename.replace("\\", "/")).name  # flatten: no directories
            target = workdir / name
            target.write_bytes(zf.read(info))
            if name.lower().endswith(".shp") and shp is None:
                shp = target
    if shp is None:  # pragma: no cover - _check_zip already requires a .shp
        raise UploadRejected("archive must contain a shapefile (.shp)")
    if not shp.with_suffix(".prj").exists() and not shp.with_suffix(".PRJ").exists():
        raise UploadRejected("shapefile has no .prj file, so its coordinate system is unknown")
    return shp


def _polygon_layer(path: Path) -> str | None:
    import pyogrio

    layers = pyogrio.list_layers(path)
    for name, geom_type in layers:
        if geom_type and "polygon" in str(geom_type).lower():
            return str(name)
    return str(layers[0][0]) if len(layers) else None


def _properties(row: Any, columns: list[str]) -> dict[str, str]:
    out = {}
    for col in columns[:MAX_PROPERTIES]:
        value = row[col]
        if value is None or (isinstance(value, float) and value != value):
            continue
        out[str(col)[:40]] = str(value)[:80]
    return out


def import_boundaries(data: bytes, filename: str) -> dict[str, Any]:
    """Parse a GIS file and return validated WGS84 boundary candidates (nothing is stored)."""
    import geopandas as gpd
    import pyogrio.errors as ogr_errors

    if len(data) > MAX_IMPORT_BYTES:
        raise UploadRejected(f"file is larger than {MAX_IMPORT_BYTES // (1024 * 1024)} MiB")
    ext = Path(filename or "").suffix.lower()
    if ext not in FORMATS:
        raise UploadRejected("supported files: zipped Shapefile (.zip), GeoJSON, KML, GeoPackage (.gpkg)")
    if not _sniff_ok(data, ext):
        raise UploadRejected(f"file content does not look like {FORMATS[ext]}")

    with tempfile.TemporaryDirectory(prefix="agrishield-boundary-") as tmp:
        path = _materialise(data, ext, Path(tmp))
        try:
            layer = _polygon_layer(path)
            gdf = gpd.read_file(path, layer=layer, engine="pyogrio")
        except (
            ogr_errors.DataSourceError,
            ogr_errors.DataLayerError,
            ogr_errors.FieldError,
            ogr_errors.FeatureError,
            ogr_errors.GeometryError,
            ogr_errors.CRSError,
            ValueError,
            OSError,
        ) as exc:
            raise UploadRejected(f"could not read {FORMATS[ext]}: {type(exc).__name__}") from exc
    source_crs = gdf.crs.to_string() if gdf.crs is not None else None
    if gdf.crs is None:
        if ext in {".geojson", ".json", ".kml"}:
            gdf = gdf.set_crs(4326)  # RFC 7946 / KML coordinates are WGS84 lon/lat by definition
        else:
            raise UploadRejected("file has no coordinate reference system")
    gdf = gdf.to_crs(4326)
    total = len(gdf)
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    gdf = gdf[gdf.geometry.geom_type.isin(["Polygon", "MultiPolygon"])]
    columns = [c for c in gdf.columns if c != gdf.geometry.name]
    candidates = []
    for i, (_, row) in enumerate(gdf.iloc[:MAX_CANDIDATES].iterrows()):
        geom = force_2d(row.geometry)
        if not isinstance(geom, Polygon | MultiPolygon):  # pragma: no cover - filtered above
            continue
        item: dict[str, Any] = {"index": i, "properties": _properties(row, columns)}
        geojson = json.loads(to_geojson(geom))  # plain lists, as a client would send
        try:
            geo = validate_boundary(geojson)
        except GeometryError as exc:
            item.update(valid=False, errors=[str(exc)], boundary=geojson)
        else:
            item.update(
                valid=True,
                errors=[],
                boundary=geo.geojson,
                area_m2=geo.area_m2,
                area_ha=round(geo.area_m2 / 10_000, 4),
                centroid=geo.centroid,
                notes=geo.notes,
            )
        candidates.append(item)
    if not candidates:
        raise UploadRejected("the file contains no polygon boundaries")
    return {
        "source_format": FORMATS[ext],
        "source_crs": source_crs or "EPSG:4326 (assumed by format)",
        "feature_count": total,
        "polygon_count": len(gdf),
        "truncated": len(gdf) > MAX_CANDIDATES,
        "reader": f"GeoPandas {gpd.__version__} (pyogrio)",
        "candidates": candidates,
    }
