"""Leakage-safe dataset splits: whole geographic groups and whole time periods stay in one split.

Pixels/tiles from the same field, tile or region are spatially autocorrelated; random pixel splits
overstate accuracy. Test sets are additionally held out in time (latest seasons) when requested.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Sample:
    sample_id: str
    region: str  # spatial grouping key (e.g. MGRS tile, district, or field cluster)
    season: str  # e.g. "2025-kharif"


def _bucket(key: str, salt: str) -> float:
    return int(hashlib.sha256(f"{salt}:{key}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def split_by_group(
    samples: Sequence[Sample],
    val_frac: float = 0.15,
    test_frac: float = 0.15,
    salt: str = "agrishield-v1",
    test_seasons: Sequence[str] = (),
) -> dict[str, list[Sample]]:
    """Deterministic split. Samples in ``test_seasons`` go to test; others are split by region hash."""
    if not 0 <= val_frac < 1 or not 0 <= test_frac < 1 or val_frac + test_frac >= 1:
        raise ValueError("invalid split fractions")
    out: dict[str, list[Sample]] = {"train": [], "val": [], "test": []}
    for s in samples:
        if s.season in test_seasons:
            out["test"].append(s)
            continue
        b = _bucket(s.region, salt)
        key = "test" if b < test_frac else "val" if b < test_frac + val_frac else "train"
        out[key].append(s)
    assert_no_leakage(out, allow_test_region_overlap=bool(test_seasons))
    return out


def assert_no_leakage(splits: dict[str, list[Sample]], allow_test_region_overlap: bool = False) -> None:
    regions = {k: {s.region for s in v} for k, v in splits.items()}
    ids = {k: {s.sample_id for s in v} for k, v in splits.items()}
    pairs = [("train", "val"), ("train", "test"), ("val", "test")]
    for a, b in pairs:
        if ids[a] & ids[b]:
            raise ValueError(f"sample ids shared between {a} and {b}")
        if regions[a] & regions[b] and not (allow_test_region_overlap and "test" in (a, b)):
            raise ValueError(f"regions shared between {a} and {b}: spatial leakage")
