"""Array <-> text encoding. VENDORED copy of backend/agrishield/ml/codec.py (keep identical; a test checks it).

``.npy`` bytes (keeps dtype and shape), zlib-compressed, base64 text: safe inside a Gradio JSON string.
"""

from __future__ import annotations

import base64
import io
import zlib

import numpy as np


def encode_array(a: np.ndarray) -> str:
    buf = io.BytesIO()
    np.save(buf, np.ascontiguousarray(a), allow_pickle=False)
    return base64.b64encode(zlib.compress(buf.getvalue(), 6)).decode("ascii")


def decode_array(text: str, max_bytes: int = 64 * 1024 * 1024) -> np.ndarray:
    raw = zlib.decompressobj().decompress(base64.b64decode(text, validate=True), max_bytes)
    return np.load(io.BytesIO(raw), allow_pickle=False)
