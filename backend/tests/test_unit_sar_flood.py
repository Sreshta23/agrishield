"""Sentinel-1 flood layer: water on standing crop vs other ground, missing SAR, unusable values."""

from __future__ import annotations

import numpy as np

from agrishield.pipeline.preprocess import Features
from agrishield.pipeline.render import MASK_NODATA
from agrishield.pipeline.sar_flood import OTHER, STANDING_CROP, flood_layers, flood_stats


def pre_features(ndvi):
    ndvi = np.asarray(ndvi, "float32")
    z = np.zeros_like(ndvi)
    return Features(ndvi=ndvi, ndmi=z, ndwi=z, valid=np.ones(ndvi.shape, bool))


def test_classifies_flooded_crop_other_ground_dry_and_no_sar():
    pre_vv = np.array([[-9.0, -9.0, -9.0, -9.0, np.nan]], "float32")
    post_vv = np.array([[-20.0, -20.0, -9.5, -12.0, -20.0]], "float32")  # 3rd: small drop; 4th: not dark
    ndvi = [[0.7, 0.1, 0.7, 0.7, 0.7]]
    in_field = np.ones((1, 5), bool)
    layer = flood_layers({"VV": pre_vv}, {"VV": post_vv}, pre_features(ndvi), in_field)
    assert layer.tolist() == [[STANDING_CROP, OTHER, 0, 0, MASK_NODATA]]
    s = flood_stats(layer, 100.0, [1.0, 2.0])
    assert s["status"] == "ok"
    assert s["flooded_standing_crop_m2"] == 100.0 and s["flooded_other_m2"] == 100.0
    assert s["sar_observed_m2"] == 400.0 and s["flooded_fraction_of_observed"] == 0.5


def test_outside_field_and_zero_values_are_not_observed():
    pre_vv = np.array([[-9.0, 0.0]], "float32")
    post_vv = np.array([[-20.0, -20.0]], "float32")
    layer = flood_layers(
        {"VV": pre_vv}, {"VV": post_vv}, pre_features([[0.7, 0.7]]), np.array([[False, True]])
    )
    assert layer.tolist() == [[MASK_NODATA, MASK_NODATA]]


def test_without_sar_the_layer_is_unavailable():
    f = pre_features(np.full((2, 2), 0.7))
    assert flood_layers(None, {"VV": np.zeros((2, 2))}, f, np.ones((2, 2), bool)) is None
    assert flood_layers({"VH": np.zeros((2, 2))}, {"VV": np.zeros((2, 2))}, f, np.ones((2, 2), bool)) is None
    assert flood_stats(None, 100.0, [None, None])["status"] == "unavailable"
