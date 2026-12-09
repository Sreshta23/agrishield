"""GeoPandas boundary import: formats, reprojection, validation and rejection of unsafe/invalid files."""

from __future__ import annotations

import io
import json
import zipfile

import geopandas as gpd
import pytest
from shapely.geometry import LineString, Polygon, box, shape

from agrishield.services.boundary_import import import_boundaries
from agrishield.services.uploads import UploadRejected

FIELD_WGS84 = box(78.400, 17.400, 78.410, 17.408)  # ~94 ha near Hyderabad


def _gdf(crs="EPSG:4326"):
    g = gpd.GeoDataFrame(
        {"survey_no": ["101/A", "102"], "village": ["Shamshabad", "Shamshabad"]},
        geometry=[FIELD_WGS84, box(78.42, 17.40, 78.425, 17.404)],
        crs="EPSG:4326",
    )
    return g.to_crs(crs)


def _file(gdf, driver, suffix, tmp_path):
    path = tmp_path / f"f{suffix}"
    gdf.to_file(path, driver=driver)
    return path.read_bytes()


def test_geojson():
    data = _gdf().to_json().encode()
    out = import_boundaries(data, "parcels.geojson")
    assert out["source_format"] == "GeoJSON" and out["polygon_count"] == 2
    first = out["candidates"][0]
    assert first["valid"] and first["properties"]["survey_no"] == "101/A"
    assert 90 < first["area_ha"] < 100
    assert shape(first["boundary"]).equals_exact(FIELD_WGS84, 1e-6)


def test_zipped_utm_shapefile_is_reprojected(tmp_path):
    _gdf("EPSG:32644").to_file(tmp_path / "parcels.shp")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in tmp_path.iterdir():
            zf.write(p, f"parcels/{p.name}")
    out = import_boundaries(buf.getvalue(), "parcels.zip")
    assert "32644" in out["source_crs"]
    got = shape(out["candidates"][0]["boundary"])
    assert got.symmetric_difference(FIELD_WGS84).area / FIELD_WGS84.area < 1e-3


def test_kml_and_geopackage(tmp_path):
    kml = import_boundaries(_file(_gdf(), "KML", ".kml", tmp_path), "farm.kml")
    assert kml["source_format"] == "KML" and kml["candidates"][0]["valid"]
    gpkg = import_boundaries(_file(_gdf("EPSG:3857"), "GPKG", ".gpkg", tmp_path), "farm.gpkg")
    assert gpkg["polygon_count"] == 2 and gpkg["candidates"][1]["valid"]


def test_invalid_polygon_is_reported_not_fatal():
    bowtie = Polygon([(78.40, 17.40), (78.41, 17.408), (78.41, 17.40), (78.40, 17.408)])
    data = gpd.GeoDataFrame(geometry=[bowtie, FIELD_WGS84], crs=4326).to_json().encode()
    out = import_boundaries(data, "x.geojson")
    assert [c["valid"] for c in out["candidates"]] == [False, True]
    assert "self-intersection" in out["candidates"][0]["errors"][0].lower()


@pytest.mark.parametrize(
    ("data", "name", "match"),
    [
        (b"{}", "x.exe", "supported files"),
        (b"PK\x03\x04junk", "x.geojson", "does not look like"),
        (b"not sqlite", "x.gpkg", "does not look like"),
        (json.dumps({"type": "FeatureCollection", "features": []}).encode(), "x.geojson", "no polygon"),
        (b"{" + b" " * (21 * 1024 * 1024), "x.geojson", "larger than"),
    ],
)
def test_rejections(data, name, match):
    with pytest.raises(UploadRejected, match=match):
        import_boundaries(data, name)


def test_lines_only_rejected():
    data = gpd.GeoDataFrame(geometry=[LineString([(78.4, 17.4), (78.5, 17.5)])], crs=4326).to_json().encode()
    with pytest.raises(UploadRejected, match="no polygon"):
        import_boundaries(data, "roads.geojson")


def test_zip_safety_and_missing_prj(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.shp", b"x")
    with pytest.raises(UploadRejected, match="unsafe"):
        import_boundaries(buf.getvalue(), "a.zip")
    _gdf().to_file(tmp_path / "p.shp")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in tmp_path.iterdir():
            if p.suffix != ".prj":
                zf.write(p, p.name)
    with pytest.raises(UploadRejected, match=r"\.prj"):
        import_boundaries(buf.getvalue(), "a.zip")
