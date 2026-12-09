"""OpenCV mask post-processing: cleanup and damage-zone extraction."""

import json

import numpy as np
from affine import Affine
from rasterio.crs import CRS
from shapely.geometry import shape

from agrishield.pipeline.postprocess import clean_mask, damage_zones
from agrishield.pipeline.preprocess import Grid

from .test_unit_pipeline_observability import run

GRID = Grid(CRS.from_epsg(32644), Affine(10, 0, 500_000, 0, -10, 1_900_000), (40, 40))


def test_clean_mask_removes_specks_fills_holes_and_respects_observed():
    m = np.zeros((40, 40), bool)
    m[5:20, 5:20] = True
    m[12, 12] = False  # pinhole
    m[30, 30] = True  # isolated speck
    observed = np.ones_like(m)
    observed[5:20, 15:20] = False  # cloud over part of the patch
    out = clean_mask(m, observed)
    assert out[12, 12] and not out[30, 30]
    assert not (out & ~observed).any()


def test_damage_zones_counts_and_areas():
    m = np.zeros((40, 40), bool)
    m[2:12, 2:12] = True  # 100 px
    m[30, 5:25] = True  # 20 px, one pixel wide
    m[35, 35] = True  # 1 px
    stats, fc = damage_zones(m, GRID)
    assert stats["zone_count"] == 3 and stats["largest_zone_m2"] == 10_000.0
    areas = [f["properties"]["area_m2"] for f in fc["features"]]
    assert areas == [10_000.0, 2_000.0, 100.0]
    for f in fc["features"]:
        g = shape(f["geometry"])
        assert g.is_valid and not g.is_empty
        lon, lat = g.centroid.x, g.centroid.y
        assert 80 < lon < 82 and 17 < lat < 18  # UTM 44N near the grid origin, in WGS84


def test_damage_zones_empty_and_capped():
    stats, fc = damage_zones(np.zeros((40, 40), bool), GRID)
    assert stats["zone_count"] == 0 and fc["features"] == []
    m = np.zeros((40, 40), bool)
    m[::4, ::4] = True
    stats, fc = damage_zones(m, GRID, max_zones=5)
    assert stats["zone_count"] == 100 and len(fc["features"]) == 5


def test_pipeline_attaches_zones():
    r = run("damage")
    zones = r.metrics["damage_zones"]
    out = next(o for o in r.outputs if o.name == "damage_zones.geojson")
    fc = json.loads(out.data)
    assert out.media_type == "application/geo+json" and zones["zone_count"] >= 1
    assert sum(f["properties"]["area_m2"] for f in fc["features"]) <= r.affected_area_m2 + 1e-6
