"""Untrusted upload validation: size, extension, magic bytes, declared MIME, raster CRS/dimensions,
PDF active content, and ZIP archive safety. Nothing is stored unless every check passes."""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

MAX_RASTER_DIM = 20_000
MAX_RASTER_BANDS = 32
MAX_IMAGE_DIM = 10_000
MAX_GEOJSON_BYTES = 5 * 1024 * 1024
ZIP_MAX_ENTRIES = 50
ZIP_MAX_TOTAL = 200 * 1024 * 1024
ZIP_MAX_RATIO = 100
ZIP_ALLOWED_EXT = {".shp", ".shx", ".dbf", ".prj", ".cpg", ".xml", ".qmd"}

TYPES = {
    # detected kind: (media type, allowed extensions)
    "geotiff": ("image/tiff", {".tif", ".tiff"}),
    "png": ("image/png", {".png"}),
    "jpeg": ("image/jpeg", {".jpg", ".jpeg"}),
    "pdf": ("application/pdf", {".pdf"}),
    "geojson": ("application/geo+json", {".geojson", ".json"}),
    "zip": ("application/zip", {".zip"}),
}
GENERIC_DECLARED = {"", "application/octet-stream", "binary/octet-stream"}
DECLARED_ALIASES = {
    "image/tiff": {"image/tiff", "image/geotiff", "image/tiff; application=geotiff"},
    "application/geo+json": {"application/geo+json", "application/json"},
    "application/zip": {"application/zip", "application/x-zip-compressed"},
}


class UploadRejected(ValueError):
    pass


@dataclass
class ValidatedUpload:
    kind: str
    media_type: str
    extension: str
    safe_filename: str
    details: dict[str, Any] = field(default_factory=dict)


def sanitize_filename(name: str) -> str:
    base = PurePosixPath(name.replace("\\", "/")).name
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._") or "upload"
    return base[-120:]


def sniff(data: bytes) -> str | None:
    if data[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        return "geotiff"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[:4] == b"PK\x03\x04":
        return "zip"
    stripped = data[:64].lstrip()
    if stripped[:1] == b"{":
        return "geojson"
    return None


def _check_raster(data: bytes, kind: str) -> dict[str, Any]:
    import rasterio
    from rasterio.io import MemoryFile

    try:
        with MemoryFile(data) as mem, mem.open() as ds:
            width, height, count = ds.width, ds.height, ds.count
            crs = ds.crs
            transform = ds.transform
            dtypes = sorted(set(ds.dtypes))
    except rasterio.errors.RasterioError as exc:
        raise UploadRejected("file could not be read as a raster image") from exc
    limit = MAX_RASTER_DIM if kind == "geotiff" else MAX_IMAGE_DIM
    if width < 1 or height < 1 or width > limit or height > limit:
        raise UploadRejected(f"raster dimensions must be between 1 and {limit} pixels per side")
    if count > MAX_RASTER_BANDS:
        raise UploadRejected(f"raster has more than {MAX_RASTER_BANDS} bands")
    details: dict[str, Any] = {"width": width, "height": height, "bands": count, "dtypes": dtypes}
    if kind == "geotiff":
        if crs is None:
            raise UploadRejected("GeoTIFF has no CRS; georeferenced imagery is required")
        if transform.is_identity:
            raise UploadRejected("GeoTIFF has no geotransform; georeferenced imagery is required")
        details["crs"] = crs.to_string()
        details["pixel_size"] = [abs(transform.a), abs(transform.e)]
    return details


def _check_pdf(data: bytes) -> dict[str, Any]:
    if b"%%EOF" not in data[-2048:]:
        raise UploadRejected("PDF appears truncated")
    lowered = data.lower()
    for marker in (b"/javascript", b"/js ", b"/launch", b"/embeddedfile", b"/openaction"):
        if marker in lowered:
            raise UploadRejected("PDF contains active or embedded content, which is not accepted")
    return {}


def _check_geojson(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_GEOJSON_BYTES:
        raise UploadRejected("GeoJSON files are limited to 5 MiB")
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UploadRejected("GeoJSON is not valid UTF-8 JSON") from exc
    if not isinstance(obj, dict) or obj.get("type") not in {
        "Feature",
        "FeatureCollection",
        "Polygon",
        "MultiPolygon",
        "Point",
        "LineString",
        "MultiPoint",
        "MultiLineString",
        "GeometryCollection",
    }:
        raise UploadRejected("file is not a GeoJSON object")
    return {"geojson_type": obj["type"]}


def _check_zip(data: bytes) -> dict[str, Any]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise UploadRejected("archive is corrupt") from exc
    with zf:
        infos = zf.infolist()
        if not infos or len(infos) > ZIP_MAX_ENTRIES:
            raise UploadRejected(f"archive must contain 1-{ZIP_MAX_ENTRIES} entries")
        total = 0
        names = []
        for info in infos:
            name = info.filename
            path = PurePosixPath(name.replace("\\", "/"))
            if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", name):
                raise UploadRejected("archive contains unsafe paths")
            if info.flag_bits & 0x1:
                raise UploadRejected("encrypted archives are not accepted")
            if info.is_dir():
                continue
            ext = path.suffix.lower()
            if ext not in ZIP_ALLOWED_EXT:
                raise UploadRejected(
                    f"archive entry type '{ext or 'none'}' is not allowed (shapefile parts only)"
                )
            total += info.file_size
            if total > ZIP_MAX_TOTAL:
                raise UploadRejected("archive expands beyond the allowed size")
            if info.compress_size and info.file_size / info.compress_size > ZIP_MAX_RATIO:
                raise UploadRejected("archive compression ratio is suspicious")
            names.append(path.name)
        if not any(n.lower().endswith(".shp") for n in names):
            raise UploadRejected("archive must contain a shapefile (.shp)")
    return {"entries": len(names), "uncompressed_bytes": total}


def validate_upload(data: bytes, filename: str, declared_type: str | None, max_bytes: int) -> ValidatedUpload:
    if not data:
        raise UploadRejected("file is empty")
    if len(data) > max_bytes:
        raise UploadRejected("file exceeds the upload size limit")
    safe = sanitize_filename(filename or "upload")
    ext = PurePosixPath(safe).suffix.lower()
    kind = sniff(data)
    if kind is None:
        raise UploadRejected(
            "file type is not supported (GeoTIFF, PNG, JPEG, PDF, GeoJSON, zipped shapefile)"
        )
    media_type, extensions = TYPES[kind]
    if ext not in extensions:
        raise UploadRejected("file extension does not match its content")
    declared = (declared_type or "").split(";")[0].strip().lower()
    if declared not in GENERIC_DECLARED and declared not in DECLARED_ALIASES.get(media_type, {media_type}):
        raise UploadRejected("declared content type does not match file content")

    if kind in {"geotiff", "png", "jpeg"}:
        details = _check_raster(data, kind)
    elif kind == "pdf":
        details = _check_pdf(data)
    elif kind == "geojson":
        details = _check_geojson(data)
    else:
        details = _check_zip(data)
    # Malware scanning is not configured in this build (client decision); record that explicitly.
    details["malware_scan"] = "not_configured"
    return ValidatedUpload(
        kind=kind, media_type=media_type, extension=ext, safe_filename=safe, details=details
    )
