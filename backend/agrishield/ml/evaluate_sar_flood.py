"""Evaluate a Sentinel-1 flood-water rule against CropDamage-Bench flood labels (and the NDVI rule).

Rule: a cropland pixel is flooded when VV backscatter dropped by at least ``drop`` dB between the pre and post
acquisitions and the post VV is at most ``level`` dB (open water is a dark, specular surface). Both thresholds
are chosen on validation events (macro over pixels, best F1) and reported on held-out test events. Burnt tiles
are scored for false alarms.

Inputs: converted tiles (`agrishield.ml.cropdamage`) with s1[4,H,W] = pre VV, pre VH, post VV, post VH (dB).
Flood labels come from GFM (itself a Sentinel-1 product), so agreement is partly circular: treat it as a
consistency check, not field validation.

Usage: python -m agrishield.ml.evaluate_sar_flood --manifest C:/agrishield-data/v2/manifest.json --out r.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from .splits import Sample, split_by_group

DROPS = [1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0]
LEVELS = [None, -12.0, -14.0, -15.0, -16.0, -17.0, -18.0, -20.0]  # None: no condition on the post VV level
NDVI_PRE_MIN, NDVI_DROP = 0.35, 0.20


def tile_counts(path: str) -> dict | None:
    d = np.load(path)
    if "s1" not in d:
        return None
    s1, ok = d["s1"], d["valid"] & d["s1_valid"]
    if ok.sum() < 100:
        return None
    y = d["y"].astype(bool) & ok
    d_vv = s1[2] - s1[0]
    out = {"n": int(ok.sum()), "pos": int(y.sum()), "rule": {}}
    pre_ndvi, post_ndvi = d["x"][8], d["x"][9]
    ndvi = ok & (pre_ndvi >= NDVI_PRE_MIN) & (pre_ndvi - post_ndvi >= NDVI_DROP)
    out["ndvi"] = [int((ndvi & y).sum()), int((ndvi & ~y).sum())]
    for drop in DROPS:
        for level in LEVELS:
            pred = ok & (d_vv <= -drop) & ((s1[2] <= level) if level is not None else True)
            out["rule"][f"{drop}|{level}"] = [int((pred & y).sum()), int((pred & ~y).sum())]
    return out


def _prf(tp: int, fp: int, pos: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / pos if pos else 0.0
    return {
        "precision": round(p, 3),
        "recall": round(r, 3),
        "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0,
        "iou": round(tp / (pos + fp), 3) if pos + fp else 0.0,
    }


def _sum(rows, key):
    return [sum(r["rule"][key][i] for r in rows) for i in (0, 1)]


def evaluate(entries: list[dict]) -> dict:
    flood, burnt = [], []
    for e in entries:
        c = tile_counts(e["path"])
        if c:
            (flood if e["hazard"].lower().startswith("flood") else burnt).append({**c, **e})
    by_id = {c["sample_id"]: c for c in flood}
    split = split_by_group(
        [Sample(c["sample_id"], c["region"], "") for c in flood], val_frac=0.45, test_frac=0.45
    )
    val = [by_id[s.sample_id] for s in split["train"] + split["val"]]
    test = [by_id[s.sample_id] for s in split["test"]]
    pos_val = sum(r["pos"] for r in val)
    best = max((_prf(*_sum(val, k), pos_val)["f1"], k) for k in val[0]["rule"])[1]
    pos = sum(r["pos"] for r in test)
    drop, level = best.split("|")
    report = {
        "dataset": "CropDamage-Bench v1 (CC-BY-4.0), doi:10.57967/hf/12035",
        "label_caveat": "Flood labels come from GFM (a Sentinel-1 product): partly circular for a SAR rule.",
        "tiles": {"flooded_with_s1": len(flood), "burnt_with_s1": len(burnt)},
        "flood_events": {"val": len({r["region"] for r in val}), "test": len({r["region"] for r in test})},
        "selected_on_val": {
            "vv_drop_db": float(drop),
            "post_vv_max_db": None if level == "None" else float(level),
        },
        "sar_rule_on_flood_test": _prf(*_sum(test, best), pos),
        "ndvi_rule_on_flood_test": _prf(
            sum(r["ndvi"][0] for r in test), sum(r["ndvi"][1] for r in test), pos
        ),
        "flood_test_pixels": pos,
    }
    if burnt:
        n = sum(r["n"] for r in burnt)
        report["burnt_tiles_false_flood_rate"] = round(sum(sum(r["rule"][best]) for r in burnt) / n, 4)
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    report = evaluate(json.loads(Path(a.manifest).read_text(encoding="utf-8")))
    Path(a.out).write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
