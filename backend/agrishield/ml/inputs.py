"""Model input layout shared by training (cropdamage.py) and inference (unet.py). No torch dependency.

10 channels: pre [B03, B04, B08, B11] reflectance, post [B03, B04, B08, B11] reflectance, pre NDVI, post NDVI.
"""

from __future__ import annotations

import numpy as np

BANDS = ("B03", "B04", "B08", "B11")
IN_CHANNELS = 2 * len(BANDS) + 2
REFLECTANCE_RANGE = (0.0, 1.5)


def sanitize_inputs(x: np.ndarray, valid: np.ndarray | None = None) -> np.ndarray:
    """Make a [10, H, W] stack safe for the network.

    Non-finite values (NaN, ±inf in source rasters) become 0 instead of float32 max, reflectance is
    clipped to [0, 1.5] and NDVI to [-1, 1], and pixels outside ``valid`` are zeroed so the network
    sees the same "no data" encoding in training and inference.
    """
    if x.ndim != 3 or x.shape[0] != IN_CHANNELS:
        raise ValueError(f"expected [{IN_CHANNELS}, H, W] input, got {x.shape}")
    out = np.where(np.isfinite(x), x, 0.0).astype("float32")
    n_refl = 2 * len(BANDS)
    np.clip(out[:n_refl], *REFLECTANCE_RANGE, out=out[:n_refl])
    np.clip(out[n_refl:], -1.0, 1.0, out=out[n_refl:])
    if valid is not None:
        out[:, ~valid] = 0.0
    return out


def stack_inputs(pre, post, pre_bands: dict, post_bands: dict) -> np.ndarray:
    """Build the sanitized network input from aligned scene bands and their ``Features`` (ndvi, valid)."""
    chans = [pre_bands[b] for b in BANDS] + [post_bands[b] for b in BANDS] + [pre.ndvi, post.ndvi]
    return sanitize_inputs(np.stack(chans), valid=pre.valid & post.valid)
