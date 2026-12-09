"""dNBR burn layer: standing crop vs residue, water guard, and graceful absence of SWIR-2."""

from __future__ import annotations

import numpy as np

from agrishield.pipeline.burn import DNBR_THRESHOLD, RESIDUE, STANDING_CROP, burn_layers, burn_stats
from agrishield.pipeline.preprocess import Features
from agrishield.pipeline.render import MASK_NODATA


def feats(ndvi, nbr, ndwi=-0.3):
    shape = np.broadcast(ndvi, 0.0 if nbr is None else nbr, ndwi).shape
    f = lambda v: np.broadcast_to(np.asarray(v, "float32"), shape).copy()  # noqa: E731
    return Features(
        ndvi=f(ndvi),
        ndmi=f(0.0),
        ndwi=f(ndwi),
        valid=np.ones(shape, bool),
        nbr=None if nbr is None else f(nbr),
    )


def test_classifies_standing_crop_residue_water_and_unobserved():
    pre_ndvi = np.array([[0.7, 0.2, 0.7, 0.7, 0.7]], "float32")
    pre_nbr = np.array([[0.5, 0.1, 0.5, 0.5, 0.5]], "float32")
    post_nbr = np.array([[0.0, -0.2, 0.0, 0.48, 0.0]], "float32")
    post_ndwi = np.array([[-0.3, -0.3, 0.2, -0.3, -0.3]], "float32")  # third pixel: open water
    observed = np.array([[True, True, True, True, False]])
    layer = burn_layers(feats(pre_ndvi, pre_nbr), feats(0.1, post_nbr, post_ndwi), observed)
    assert layer.tolist() == [[STANDING_CROP, RESIDUE, 0, 0, MASK_NODATA]]
    s = burn_stats(layer, feats(pre_ndvi, pre_nbr), feats(0.1, post_nbr), 100.0)
    assert s["status"] == "ok" and s["burnt_standing_crop_m2"] == 100.0 and s["burnt_residue_m2"] == 100.0
    assert s["burnt_fraction_of_observed"] == 0.5 and s["dnbr_threshold"] == DNBR_THRESHOLD


def test_without_swir2_the_layer_is_unavailable():
    pre, post = feats(np.full((2, 2), 0.7), None), feats(np.full((2, 2), 0.2), None)
    assert burn_layers(pre, post, np.ones((2, 2), bool)) is None
    s = burn_stats(None, pre, post, 100.0)
    assert s["status"] == "unavailable" and "B12" in s["reason"]
