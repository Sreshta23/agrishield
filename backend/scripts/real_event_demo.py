"""Run the live pipeline on a labelled CropDamage-Bench chip and compare it with the label, pixel by pixel.

The field is the chip's footprint (512 x 512 px at 10 m, about 2 600 ha). Imagery comes live from Google
Earth Engine (GEE_PROJECT from backend/.env or --project), exactly as the worker fetches it. The label
(1 damaged cropland, 2 undamaged cropland) is reprojected onto the assessment grid; only labelled cropland
pixels that the assessment observed are scored. Then the claim verification is shown for a truthful claim
(the label's damaged area and band) and an inflated one.

Labels come from satellite products (GFM floods, MODIS/dNBR burns), not field surveys, and the label date can
differ from the Sentinel-2 dates used here: read the numbers as agreement, not ground truth.

Usage (from backend/):
  uv run python scripts/real_event_demo.py --tar C:/agrishield-data/raw/burnt-000057.tar \
      --chip MC202561930641_r0054_c0103 --event fire --pre 2025-04-20 2025-05-03 --post 2025-05-16 2025-05-31
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tarfile
from datetime import date
from pathlib import Path

import numpy as np
from dotenv import dotenv_values
from rasterio.io import MemoryFile
from rasterio.warp import Resampling, reproject, transform_bounds

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agrishield.ml.severity import severity_for
from agrishield.pipeline.assessment import compute_assessment
from agrishield.pipeline.inference.baseline import SpectralChangeBaseline
from agrishield.pipeline.providers.earthengine import (
    EarthEngineImageryProvider,
    LiveEarthEngineClient,
)
from agrishield.services.verification import AssessmentFacts, verify_claim


def read_label(tar_path: str, chip: str):
    with tarfile.open(tar_path) as tf:
        for m in tf:
            if m.isfile() and Path(m.name).name == f"{chip}.label.tif":
                data = tf.extractfile(m).read()
                break
        else:
            raise SystemExit(f"{chip}.label.tif not found in {tar_path}")
    with MemoryFile(data) as mem, mem.open() as ds:
        return ds.read(1), ds.crs, ds.transform, ds.bounds


def scores(pred: np.ndarray, truth: np.ndarray, pixel_m2: float) -> dict:
    tp, fp, fn = int((pred & truth).sum()), int((pred & ~truth).sum()), int((~pred & truth).sum())
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {
        "precision": round(p, 3),
        "recall": round(r, 3),
        "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0,
        "iou": round(tp / (tp + fp + fn), 3) if tp + fp + fn else 0.0,
        "predicted_ha": round(float(pred.sum()) * pixel_m2 / 10_000, 2),
        "label_ha": round(float(truth.sum()) * pixel_m2 / 10_000, 2),
    }


def raster(outputs, name: str):
    out = next((o for o in outputs if o.name == name), None)
    if out is None:
        return None
    with MemoryFile(out.data) as mem, mem.open() as ds:
        return ds.read(1), ds.crs, ds.transform


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tar", required=True)
    ap.add_argument("--chip", required=True)
    ap.add_argument("--event", default="other", help="claim event type: flood, fire, ...")
    ap.add_argument("--pre", nargs=2, required=True, metavar=("START", "END"))
    ap.add_argument("--post", nargs=2, required=True, metavar=("START", "END"))
    ap.add_argument("--cloud", type=float, default=40)
    ap.add_argument("--project")
    ap.add_argument("--out")
    a = ap.parse_args()

    label, lcrs, ltransform, lbounds = read_label(a.tar, a.chip)
    w, s, e, n = transform_bounds(lcrs, "EPSG:4326", *lbounds)
    field = {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
    env = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    project = a.project or os.environ.get("GEE_PROJECT") or env.get("GEE_PROJECT")
    if not project:
        raise SystemExit("set GEE_PROJECT in backend/.env or pass --project")
    provider = EarthEngineImageryProvider(LiveEarthEngineClient(project))
    win = lambda pair: (date.fromisoformat(pair[0]), date.fromisoformat(pair[1]))  # noqa: E731
    r = compute_assessment(field, win(a.pre), win(a.post), a.cloud, provider, SpectralChangeBaseline())

    mask, crs, transform = raster(r.outputs, "damage_mask.tif")
    truth_on_grid = np.zeros(mask.shape, dtype="uint8")
    reproject(
        label,
        truth_on_grid,
        src_transform=ltransform,
        src_crs=lcrs,
        dst_transform=transform,
        dst_crs=crs,
        resampling=Resampling.nearest,
        src_nodata=0,
        dst_nodata=0,
    )
    pixel_m2 = abs(transform.a * transform.e)
    scored = np.isin(truth_on_grid, (1, 2)) & np.isin(mask, (0, 1))
    truth = (truth_on_grid == 1)[scored]
    report = {
        "chip": a.chip,
        "event": a.event,
        "scenes": {"pre": r.pre.ref.source_id, "post": r.post.ref.source_id},
        "scored_cropland_ha": round(float(scored.sum()) * pixel_m2 / 10_000, 1),
        "observed_fraction": r.uncertainty["observed_fraction"],
        "ndvi_rule_vs_label": scores((mask == 1)[scored], truth, pixel_m2),
    }
    burn = raster(r.outputs, "burn_mask.tif")
    if burn is not None:
        b = burn[0]
        report["burn_any_vs_label"] = scores(np.isin(b, (1, 2))[scored], truth, pixel_m2)
        report["burn_standing_crop_vs_label"] = scores((b == 1)[scored], truth, pixel_m2)
        report["burn_metrics"] = r.metrics["burn"]

    label_ha = report["ndvi_rule_vs_label"]["label_ha"]
    facts = AssessmentFacts(
        field_area_m2=r.field_area_m2,
        affected_area_m2=r.affected_area_m2,
        affected_low_m2=r.affected_low_m2,
        affected_high_m2=r.affected_high_m2,
        severity=r.severity,
        observed_fraction=r.uncertainty["observed_fraction"],
        pre_acquired=r.pre.ref.acquired_at.date(),
        post_acquired=r.post.ref.acquired_at.date(),
        synthetic=False,
        burnt_standing_crop_m2=r.metrics["burn"].get("burnt_standing_crop_m2"),
        burnt_residue_m2=r.metrics["burn"].get("burnt_residue_m2"),
        event_type=a.event,
    )
    loss = date.fromisoformat(a.pre[1])
    claims = {
        "truthful (label area and band)": (
            label_ha * 10_000,
            severity_for(label_ha * 10_000 / r.field_area_m2),
        ),
        "inflated (90% of field, severe)": (0.9 * r.field_area_m2, "severe"),
    }
    report["claim_verification"] = {}
    for name, (area, sev) in claims.items():
        v = verify_claim(area, sev if sev != "none" else None, loss, facts)
        report["claim_verification"][name] = {
            "claimed_ha": round(area / 10_000, 1),
            "claimed_level": sev,
            "verdict": v["verdict"],
            "risk_score": v["risk_score"],
            "findings": [f["code"] for f in v["findings"]],
        }
    report["satellite"] = {"affected_ha": round(r.affected_area_m2 / 10_000, 1), "severity": r.severity}
    text = json.dumps(report, indent=1, default=str)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
