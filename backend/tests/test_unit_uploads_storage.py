"""Unit tests: upload validation, local signed URLs, Supabase Storage adapter."""

import io
import zipfile

import numpy as np
import pytest
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from agrishield.services.uploads import UploadRejected, sanitize_filename, validate_upload
from agrishield.storage import LocalObjectStore, SignedUrlInvalid, StorageError, SupabaseObjectStore

MAX = 5 * 1024 * 1024


def geotiff(crs="EPSG:32644", width=20, height=10):
    profile = {"driver": "GTiff", "width": width, "height": height, "count": 1, "dtype": "uint8"}
    if crs:
        profile.update(crs=crs, transform=from_origin(500000, 2000000, 10, 10))
    with MemoryFile() as mem:
        with mem.open(**profile) as ds:
            ds.write(np.ones((height, width), dtype="uint8"), 1)
        return mem.read()


def test_geotiff_with_crs_accepted():
    v = validate_upload(geotiff(), "scene.tif", "image/tiff", MAX)
    assert (
        v.kind == "geotiff"
        and v.details["crs"] == "EPSG:32644"
        and v.details["malware_scan"] == "not_configured"
    )


def test_geotiff_without_crs_rejected():
    with pytest.raises(UploadRejected, match="CRS"), rasterio.Env():
        validate_upload(geotiff(crs=None), "scene.tif", "image/tiff", MAX)


@pytest.mark.parametrize(
    ("data", "name", "declared", "fragment"),
    [
        (b"", "a.pdf", "application/pdf", "empty"),
        (b"%PDF-1.7\n/JavaScript (app.alert)\n%%EOF", "a.pdf", "application/pdf", "active"),
        (b"%PDF-1.7\nhello", "a.pdf", "application/pdf", "truncated"),
        (b"%PDF-1.7\n%%EOF", "a.tif", "image/tiff", "extension"),
        (b"%PDF-1.7\n%%EOF", "a.pdf", "image/png", "declared content type"),
        (b"MZ\x90\x00binary", "a.exe", "application/octet-stream", "not supported"),
        (b"{not json", "a.geojson", "application/geo+json", "not valid"),
        (b'{"type": "Banana"}', "a.geojson", "application/geo+json", "not a GeoJSON"),
    ],
)
def test_rejections(data, name, declared, fragment):
    with pytest.raises(UploadRejected) as exc:
        validate_upload(data, name, declared, MAX)
    assert fragment.lower() in str(exc.value).lower()


def test_size_limit():
    with pytest.raises(UploadRejected, match="limit"):
        validate_upload(b"%PDF-" + b"0" * 100 + b"%%EOF", "a.pdf", "application/pdf", 50)


def _zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def test_shapefile_zip_accepted():
    v = validate_upload(_zip([("f.shp", b"x" * 10), ("f.dbf", b"y"), ("f.prj", b"z")]), "f.zip", None, MAX)
    assert v.kind == "zip" and v.details["entries"] == 3


@pytest.mark.parametrize(
    ("entries", "fragment"),
    [
        ([("../../etc/passwd.shp", b"x")], "unsafe paths"),
        ([("/abs/f.shp", b"x")], "unsafe paths"),
        ([("f.shp", b"x"), ("run.exe", b"y")], "not allowed"),
        ([("f.dbf", b"x")], "must contain a shapefile"),
        ([("f.shp", b"\0" * 2_000_000)], "compression ratio"),
    ],
)
def test_zip_safety(entries, fragment):
    with pytest.raises(UploadRejected) as exc:
        validate_upload(_zip(entries), "f.zip", "application/zip", MAX)
    assert fragment in str(exc.value)


def test_filename_sanitized():
    assert sanitize_filename("../../evil name<script>.tif") == "evil_name_script_.tif"


# ---- local store ---------------------------------------------------------------------------------
@pytest.fixture()
def store(tmp_path):
    return LocalObjectStore(str(tmp_path), "bucket", "secret", "http://api")


def test_local_put_get_and_signed_url(store):
    store.put("org/a/b.txt", b"hello", "text/plain")
    token = store.sign("org/a/b.txt", 60, "b.txt", "text/plain")
    assert store.verify(token)["k"] == "org/a/b.txt"
    assert store.get("org/a/b.txt") == b"hello"


def test_local_signed_url_expired_and_tampered(store):
    token = store.sign("org/a/b.txt", 60, "b.txt", "text/plain", now=1_000)
    with pytest.raises(SignedUrlInvalid, match="expired"):
        store.verify(token)
    good = store.sign("org/a/b.txt", 60, "b.txt", "text/plain")
    body, sig = good.split(".")
    with pytest.raises(SignedUrlInvalid):
        store.verify(body + "." + sig[:-2] + "AA")
    other = LocalObjectStore(str(store.root), "other-bucket", "secret", "http://api")
    with pytest.raises(SignedUrlInvalid):
        other.verify(good)


@pytest.mark.parametrize("key", ["../x", "/abs", "a//b", "a/../../b", ".hidden", ""])
def test_unsafe_keys_rejected(store, key):
    with pytest.raises(StorageError):
        store.put(key, b"x", "text/plain")


# ---- supabase adapter (HTTP mocked; real project behavior must be verified in staging) -----------
def test_supabase_store_requests(requests_mock):
    s = SupabaseObjectStore("https://ref.supabase.co", "service-key", "private")
    put = requests_mock.post("https://ref.supabase.co/storage/v1/object/private/org/a.pdf", json={"Key": "x"})
    s.put("org/a.pdf", b"%PDF", "application/pdf")
    assert put.last_request.headers["Authorization"] == "Bearer service-key"
    assert put.last_request.headers["x-upsert"] == "true"
    requests_mock.post(
        "https://ref.supabase.co/storage/v1/object/sign/private/org/a.pdf",
        json={"signedURL": "/object/sign/private/org/a.pdf?token=abc"},
    )
    url = s.signed_download_url("org/a.pdf", 120, "r.pdf", "application/pdf")
    assert url == "https://ref.supabase.co/storage/v1/object/sign/private/org/a.pdf?token=abc&download=r.pdf"
    assert requests_mock.last_request.json() == {"expiresIn": 120}


def test_supabase_store_errors_classified(requests_mock):
    s = SupabaseObjectStore("https://ref.supabase.co", "service-key", "private")
    requests_mock.post("https://ref.supabase.co/storage/v1/object/private/k", status_code=503)
    with pytest.raises(StorageError) as exc:
        s.put("k", b"x", "text/plain")
    assert exc.value.transient
    requests_mock.post("https://ref.supabase.co/storage/v1/object/private/k2", status_code=403, text="denied")
    with pytest.raises(StorageError) as exc:
        s.put("k2", b"x", "text/plain")
    assert not exc.value.transient
