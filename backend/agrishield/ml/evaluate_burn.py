"""Evaluate burn-scar detection (dNBR) and the NDVI rule on CropDamage-Bench labels.

Answers three questions with numbers, on cropland pixels labelled damaged (1) or undamaged (2):
1. How much labelled burnt cropland does the official NDVI-drop rule catch?
2. How well does dNBR = NBR_pre - NBR_post (NBR = (B08 - B12) / (B08 + B12)) separate burnt from unburnt
   cropland? The threshold is chosen on validation events and reported on held-out test events.
3. How often does the burn rule fire on flooded chips (a burn false alarm)?

Caveat: the burn labels in CropDamage-Bench come from MODIS burned-area / dNBR products, so agreement with a
dNBR rule is partly circular; treat it as a consistency check, not field validation.

Usage: python -m agrishield.ml.evaluate_burn --tars C:/agrishield-data/raw/*.tar --out report.json
"""

from __future__ import annotations

import argparse
import json
import tarfile
from collections import defaultdict
from pathlib import Path

import numpy as np

from .cropdamage import _read
from .splits import Sample, split_by_group

B = {"B03": 1, "B04": 2, "B08": 6, "B11": 9, "B12": 10}  # positions in the 12-band s2 files
THRESHOLDS = [round(t, 3) for t in np.arange(0.05, 0.701, 0.025)]
PRE_VEG_MIN_NDVI = 0.35  # same as the official NDVI rule
NDVI_DROP = 0.20


def _ratio(a, b):
    with np.errstate(divide="ignore", invalid="ignore"):
        d = a + b
        return np.where(np.abs(d) > 1e-6, (a - b) / d, np.nan)


def chip_counts(files: dict[str, bytes]) -> dict | None:
    label = _read(files["label.tif"])[0]
    s = {}
    ok = np.isin(label, (1, 2))
    for when in ("pre", "post"):
        arr = _read(files[f"s2_{when}.tif"]).astype("float32")
        if arr.shape[0] < 11:
            return None
        ok &= np.all(arr[:11] != 0, axis=0)
        s[when] = {k: arr[i] / 10_000.0 for k, i in B.items()}
    ndvi = {w: _ratio(s[w]["B08"], s[w]["B04"]) for w in s}
    nbr = {w: _ratio(s[w]["B08"], s[w]["B12"]) for w in s}
    ndwi_post = _ratio(s["post"]["B03"], s["post"]["B08"])
    dnbr = nbr["pre"] - nbr["post"]
    ok &= np.isfinite(dnbr) & np.isfinite(ndvi["pre"]) & np.isfinite(ndvi["post"])
    if ok.sum() < 100:
        return None
    y = (label == 1) & ok
    veg = ndvi["pre"] >= PRE_VEG_MIN_NDVI
    rule = veg & (ndvi["pre"] - ndvi["post"] >= NDVI_DROP)
    dry = ndwi_post < 0  # open water / flooded soil is not a burn scar
    out = {
        "n": int(ok.sum()),
        "pos": int(y.sum()),
        "pos_pre_vegetated": int((y & veg).sum()),
        "rule_tp": int((rule & y).sum()),
        "rule_fp": int((rule & ok & ~y).sum()),
        "dnbr": {},
    }
    for t in THRESHOLDS:
        for guard in (False, True):
            pred = ok & (dnbr >= t) & (dry if guard else True)
            out["dnbr"][f"{t}|{int(guard)}"] = [int((pred & y).sum()), int((pred & ~y).sum())]
    return out


def _prf(tp: int, fp: int, pos: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / pos if pos else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    iou = tp / (pos + fp) if pos + fp else 0.0
    return {"precision": round(p, 3), "recall": round(r, 3), "f1": round(f, 3), "iou": round(iou, 3)}


def _sum(rows: list[dict], key: str) -> list[int]:
    return [sum(r["dnbr"][key][i] for r in rows) for i in (0, 1)]


def evaluate(tars: list[str]) -> dict:
    chips: list[dict] = []
    for tar_path in tars:
        hazard = "burnt" if "burnt" in Path(tar_path).name else "flooded"
        files: dict[str, dict[str, bytes]] = defaultdict(dict)
        with tarfile.open(tar_path) as tf:
            for m in tf:
                if not m.isfile():
                    continue
                chip, _, suffix = Path(m.name).name.partition(".")
                if suffix in ("label.tif", "s2_pre.tif", "s2_post.tif"):
                    files[chip][suffix] = tf.extractfile(m).read()
        for chip_id, f in sorted(files.items()):
            if len(f) < 3:
                continue
            try:
                c = chip_counts(f)
            except Exception:  # noqa: BLE001  (a corrupt chip must not stop the evaluation)
                c = None
            if c:
                chips.append({**c, "chip": chip_id, "event": chip_id.split("_r")[0], "hazard": hazard})
    burnt = [c for c in chips if c["hazard"] == "burnt"]
    flooded = [c for c in chips if c["hazard"] == "flooded"]
    # A threshold rule has nothing to train: whole events go to threshold selection (val) or to test.
    by_id = {c["chip"]: c for c in burnt}
    split = split_by_group([Sample(c["chip"], c["event"], "") for c in burnt], val_frac=0.45, test_frac=0.45)
    part = {
        "val": [by_id[s.sample_id] for s in split["train"] + split["val"]],
        "test": [by_id[s.sample_id] for s in split["test"]],
    }

    best = {}
    for guard in (0, 1):
        scored = []
        for t in THRESHOLDS:
            tp, fp = _sum(part["val"], f"{t}|{guard}")
            scored.append((_prf(tp, fp, sum(r["pos"] for r in part["val"]))["f1"], t))
        best[guard] = max(scored)[1]

    test = part["test"]
    pos = sum(r["pos"] for r in test)
    report = {
        "dataset": "CropDamage-Bench v1 (CC-BY-4.0), doi:10.57967/hf/12035",
        "chips": {"burnt": len(burnt), "flooded": len(flooded)},
        "burnt_events": {k: len({r["event"] for r in v}) for k, v in part.items()},
        "label_caveat": "Burn labels come from MODIS burned-area/dNBR products: partly circular for a dNBR rule.",
        "burnt_test_pixels": pos,
        "share_of_burnt_label_on_pre_vegetated_pixels": round(
            sum(r["pos_pre_vegetated"] for r in test) / pos, 3
        )
        if pos
        else None,
        "ndvi_rule_on_burnt_test": _prf(
            sum(r["rule_tp"] for r in test), sum(r["rule_fp"] for r in test), pos
        ),
        "dnbr_threshold_selected_on_val": best[0],
        "dnbr_on_burnt_test": _prf(*_sum(test, f"{best[0]}|0"), pos),
        "dnbr_with_water_guard_threshold": best[1],
        "dnbr_with_water_guard_on_burnt_test": _prf(*_sum(test, f"{best[1]}|1"), pos),
    }
    if flooded:
        n = sum(r["n"] for r in flooded)
        for guard, key in ((0, "flood_false_burn_rate"), (1, "flood_false_burn_rate_with_water_guard")):
            tp, fp = _sum(flooded, f"{best[guard]}|{guard}")
            report[key] = round((tp + fp) / n, 4) if n else None
        report["flooded_pixels"] = n
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tars", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    report = evaluate(args.tars)
    Path(args.out).write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
