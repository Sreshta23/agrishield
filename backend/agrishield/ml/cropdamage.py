"""Convert CropDamage-Bench shards (CC-BY-4.0, Adrah et al. 2026) into training tiles for the U-Net.

Source: https://huggingface.co/datasets/eadrah/AgDamage_Benchmark_v1 (doi:10.57967/hf/12035).
Each chip: 512x512 px at 10 m (UTM). `s2_pre`/`s2_post` have 12 bands (B2 B3 B4 B5 B6 B7 B8 B8A B9 B11 B12
as reflectance x 10,000, then NDVI); `label` band 1 = 1 damaged cropland, 2 undamaged cropland,
3 excluded cropland, 4 non-cropland, 255 never observed. Pixel value 0 = no data.

Output per chip (.npz): x[10,H,W] float32 = pre/post [B03,B04,B08,B11] reflectance + pre/post NDVI
(same channels and NDVI formula as the live pipeline, see ml/unet.py::stack_inputs), y[H,W] uint8
(1 damaged, 0 undamaged cropland), valid[H,W] bool (cropland labelled 1/2 with valid imagery).
When the chip has usable Sentinel-1 GRD: s1[4,H,W] float32 = pre VV, pre VH, post VV, post VH backscatter
in dB, and s1_valid[H,W] bool (finite, non-zero, plausible dB in both dates).
Labels are derived from satellite products (GFM floods, MODIS/dNBR burns), not field surveys.

Usage: python -m agrishield.ml.cropdamage --tars a.tar b.tar --manifests Burnt_manifest.csv ... --out DIR
"""

from __future__ import annotations

import argparse
import csv
import json
import tarfile
from collections import defaultdict
from pathlib import Path

import numpy as np
import rasterio
from rasterio.io import MemoryFile

from .inputs import sanitize_inputs

S2_INDEX = {"B03": 1, "B04": 2, "B08": 6, "B11": 9}  # positions in the 12-band s2 files
REQUIRED = ("label.tif", "s2_pre.tif", "s2_post.tif")
SAR = ("s1_pre.tif", "s1_post.tif")
SAR_DB_RANGE = (-50.0, 15.0)  # plausible sigma0 in dB; outside this is treated as invalid


def _ndvi(nir: np.ndarray, red: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        d = nir + red
        return np.where(np.abs(d) > 1e-6, (nir - red) / d, np.nan).astype("float32")


def _read(data: bytes) -> np.ndarray:
    with MemoryFile(data) as mem, mem.open() as ds:
        return ds.read()


def chip_to_arrays(files: dict[str, bytes]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    label = _read(files["label.tif"])[0]
    stacks, ndvis, ok = [], [], np.ones(label.shape, bool)
    for key in ("s2_pre.tif", "s2_post.tif"):
        s2 = _read(files[key]).astype("float32")
        if s2.shape[0] < 10:
            raise ValueError(f"{key} has {s2.shape[0]} bands, expected 12")
        bands = {b: s2[i] / 10_000.0 for b, i in S2_INDEX.items()}
        ok &= np.all(s2[:11] != 0, axis=0)  # 0 = no data
        for b in bands.values():
            ok &= np.isfinite(b) & (b >= -0.05) & (b <= 1.5)  # same plausibility rule as the pipeline
        stacks.append([bands[b] for b in ("B03", "B04", "B08", "B11")])
        ndvis.append(_ndvi(bands["B08"], bands["B04"]))
    ok &= np.isfinite(ndvis[0]) & np.isfinite(ndvis[1])
    x = sanitize_inputs(np.stack(stacks[0] + stacks[1] + ndvis), valid=ok)
    valid = ok & np.isin(label, (1, 2))
    y = (label == 1).astype("uint8")
    return x, y, valid


def sar_to_arrays(files: dict[str, bytes], shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray] | None:
    """Pre/post Sentinel-1 [VV, VH] in dB -> (s1[4,H,W], s1_valid[H,W]); None if absent or mis-shaped."""
    if any(k not in files for k in SAR):
        return None
    layers, ok = [], np.ones(shape, bool)
    for key in SAR:
        s1 = _read(files[key]).astype("float32")
        if s1.shape[0] < 2 or s1.shape[1:] != shape:
            return None
        for band in s1[:2]:
            ok &= np.isfinite(band) & (band != 0) & (band >= SAR_DB_RANGE[0]) & (band <= SAR_DB_RANGE[1])
            layers.append(band)
    s1 = np.stack(layers)
    s1[:, ~ok] = 0.0
    return np.where(np.isfinite(s1), s1, 0.0).astype("float32"), ok


def convert(tars: list[str], manifests: list[str], out: str, min_valid_frac: float = 0.05) -> dict:
    meta = {}
    for m in manifests:
        with open(m, encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                meta[row["chip_id"]] = row
    out_dir = Path(out)
    (out_dir / "tiles").mkdir(parents=True, exist_ok=True)
    entries, skipped = [], defaultdict(int)
    for tar_path in tars:
        chips: dict[str, dict[str, bytes]] = defaultdict(dict)
        with tarfile.open(tar_path) as tf:
            for member in tf:
                if not member.isfile():
                    continue
                name = Path(member.name).name
                chip, _, suffix = name.partition(".")
                if suffix in REQUIRED or suffix in SAR:
                    chips[chip][suffix] = tf.extractfile(member).read()
        for chip_id, files in sorted(chips.items()):
            row = meta.get(chip_id)
            if row is None:
                skipped["not_in_manifest"] += 1
                continue
            if any(k not in files for k in REQUIRED):
                skipped["missing_s2_or_label"] += 1
                continue
            if row.get("qc_verdict") in {"s2_unusable", "both_unusable", "cloudy"}:
                skipped[f"qc_{row['qc_verdict']}"] += 1
                continue
            try:
                x, y, valid = chip_to_arrays(files)
            except (ValueError, rasterio.errors.RasterioError) as exc:
                skipped[f"unreadable:{type(exc).__name__}"] += 1
                continue
            if valid.mean() < min_valid_frac:
                skipped["too_few_labelled_cropland_pixels"] += 1
                continue
            arrays = {"x": x, "y": y, "valid": valid}
            sar = None
            if row.get("qc_verdict") not in {"s1_unusable", "both_unusable"}:
                try:
                    sar = sar_to_arrays(files, y.shape)
                except rasterio.errors.RasterioError:
                    sar = None
            if sar is not None:
                arrays["s1"], arrays["s1_valid"] = sar
            else:
                skipped["no_usable_s1_kept_optical_only"] += 1
            path = out_dir / "tiles" / f"{chip_id}.npz"
            np.savez_compressed(path, **arrays)
            entries.append(
                {
                    "sample_id": chip_id,
                    "region": row["event_id"],  # group by event: no event appears in two splits
                    "season": (row.get("event_date_start") or "unknown")[:4],
                    "hazard": row.get("hazard"),
                    "country": row.get("country") or row.get("continent"),
                    "path": str(path),
                    "damaged_frac_of_labelled": round(float(y[valid].mean()), 4),
                    "labelled_frac": round(float(valid.mean()), 4),
                    "has_s1": sar is not None,
                }
            )
    (out_dir / "manifest.json").write_text(json.dumps(entries, indent=1), encoding="utf-8")
    summary = {
        "tiles": len(entries),
        "tiles_with_s1": sum(e["has_s1"] for e in entries),
        "events": len({e["region"] for e in entries}),
        "skipped": dict(skipped),
        "source": "CropDamage-Bench v1 (CC-BY-4.0), doi:10.57967/hf/12035",
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--tars", nargs="+", required=True)
    ap.add_argument("--manifests", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    print(json.dumps(convert(args.tars, args.manifests, args.out), indent=1))


if __name__ == "__main__":  # pragma: no cover
    main()
