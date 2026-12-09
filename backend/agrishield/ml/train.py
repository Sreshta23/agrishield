"""Train and evaluate the U-Net/ResNet-50 damage-segmentation baseline.

Input: a manifest from `agrishield.ml.cropdamage` (or any .npz tiles with x[10,H,W], y[H,W], valid[H,W]).
Splits are grouped by `region` (event id for CropDamage-Bench), so test events are never seen in training.
The decision threshold is chosen on the validation split; metrics are reported on the test split only,
next to the rule-based spectral baseline on the same pixels. The evaluation report is written with
approval status `pending_client_review`; this script never approves a model.

    python -m agrishield.ml.train --manifest DIR/manifest.json --out runs/exp1 --epochs 40 --encoder imagenet
    python -m agrishield.ml.train ... --encoder ssl4eo --ssl4eo-weights resnet50_sentinel2_all_moco-df8b932e.pth

SSL4EO-S12 weights (Wang et al. 2023; CC-BY-4.0; Hugging Face torchgeo/resnet50_sentinel2_all_moco) are a
ResNet-50 pretrained with MoCo on 13-band Sentinel-2. Its first convolution is mapped onto our channels by
band: each of B03, B04, B08 and B11 takes that band's filters (halved, because pre and post both feed them);
the two NDVI channels start at zero.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.utils.data import DataLoader, Dataset

from .evaluate import EvalSample, build_report, write_report
from .metrics import segmentation_metrics
from .splits import Sample, split_by_group
from .unet import UNetResNet50

SSL4EO_BAND_INDEX = {"B03": 2, "B04": 3, "B08": 7, "B11": 11}  # in B1..B12 incl. B8A, B10


def _sha256(path: str) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


BASELINE_PRE_NDVI, BASELINE_DROP = 0.35, 0.20  # same rule as pipeline/inference/baseline.py


class TileDataset(Dataset):
    def __init__(self, entries: list[dict], crop: int | None, augment: bool):
        self.entries, self.crop, self.augment = entries, crop, augment

    def __len__(self):
        return len(self.entries)

    def __getitem__(self, i):
        d = np.load(self.entries[i]["path"])
        x, y, valid = d["x"], d["y"].astype("float32"), d["valid"]
        if self.crop and x.shape[-1] > self.crop:
            # bias crops toward labelled cropland so batches are not mostly ignored pixels
            for _ in range(10):
                r = np.random.randint(0, x.shape[-2] - self.crop + 1)
                c = np.random.randint(0, x.shape[-1] - self.crop + 1)
                if valid[r : r + self.crop, c : c + self.crop].mean() > 0.2:
                    break
            sl = (slice(r, r + self.crop), slice(c, c + self.crop))
            x, y, valid = x[(slice(None), *sl)], y[sl], valid[sl]
        if self.augment:
            if np.random.rand() < 0.5:
                x, y, valid = x[..., ::-1], y[..., ::-1], valid[..., ::-1]
            if np.random.rand() < 0.5:
                x, y, valid = x[..., ::-1, :], y[::-1], valid[::-1]
            k = np.random.randint(4)
            x, y, valid = np.rot90(x, k, (1, 2)), np.rot90(y, k), np.rot90(valid, k)
        return (
            torch.from_numpy(np.ascontiguousarray(x)),
            torch.from_numpy(np.ascontiguousarray(y)),
            torch.from_numpy(np.ascontiguousarray(valid)),
        )


def masked_loss(logits, y, valid, pos_weight: float):
    """Weighted BCE + soft Dice over valid (labelled cropland) pixels only."""
    logits = logits.squeeze(1).float()
    if valid.sum() == 0:
        return logits.sum() * 0.0
    lv, yv = logits[valid], y[valid]
    bce = nn.functional.binary_cross_entropy_with_logits(
        lv, yv, pos_weight=torch.tensor(pos_weight, device=lv.device)
    )
    p = torch.sigmoid(lv)
    dice = 1 - (2 * (p * yv).sum() + 1) / (p.sum() + yv.sum() + 1)
    return bce + dice


def _ssl4eo_init(net: UNetResNet50, weights: str) -> None:
    from .inputs import BANDS

    sd = torch.load(weights, map_location="cpu", weights_only=True)
    for name in ("layer1", "layer2", "layer3", "layer4"):
        part = {k[len(name) + 1 :]: v for k, v in sd.items() if k.startswith(name + ".")}
        getattr(net, name.replace("layer", "l")).load_state_dict(part)
    net.stem[1].load_state_dict({k[4:]: v for k, v in sd.items() if k.startswith("bn1.")})
    w13 = sd["conv1.weight"]  # [64, 13, 7, 7]
    if w13.shape[1] != 13:
        raise ValueError(f"expected a 13-band first conv, got {tuple(w13.shape)}")
    w = torch.zeros_like(net.stem[0].weight)
    for i, band in enumerate(BANDS):
        src = w13[:, SSL4EO_BAND_INDEX[band]]
        w[:, i] = 0.5 * src  # pre-event band
        w[:, len(BANDS) + i] = 0.5 * src  # post-event band
    with torch.no_grad():
        net.stem[0].weight.copy_(w)


def build_net(encoder: str = "random", ssl4eo_weights: str | None = None) -> UNetResNet50:
    net = UNetResNet50()
    if encoder == "ssl4eo":
        if not ssl4eo_weights:
            raise SystemExit("--encoder ssl4eo needs --ssl4eo-weights PATH")
        _ssl4eo_init(net, ssl4eo_weights)
    elif encoder == "imagenet":
        # Encoder initialised from torchvision's ImageNet ResNet-50 (downloaded once by torchvision).
        # The 10-channel first conv starts from the mean of the RGB filters.
        from torchvision.models import ResNet50_Weights, resnet50

        ref = resnet50(weights=ResNet50_Weights.IMAGENET1K_V2)
        enc_layers = {"l1": ref.layer1, "l2": ref.layer2, "l3": ref.layer3, "l4": ref.layer4}
        for name, layer in enc_layers.items():
            getattr(net, name).load_state_dict(layer.state_dict())
        net.stem[1].load_state_dict(ref.bn1.state_dict())
        with torch.no_grad():
            w = ref.conv1.weight.mean(dim=1, keepdim=True)
            net.stem[0].weight.copy_(w.repeat(1, net.stem[0].weight.shape[1], 1, 1))
    return net


@torch.no_grad()
def predict_probs(net, entries, device) -> list[tuple[dict, np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    net.eval()
    out = []
    for e in entries:
        d = np.load(e["path"])
        x = torch.from_numpy(d["x"])[None].to(device)
        with torch.autocast(device_type=device.type, dtype=torch.float16, enabled=device.type == "cuda"):
            p = torch.sigmoid(net(x).float())[0, 0].cpu().numpy()
        out.append((e, p, d["y"].astype(bool), d["valid"], d["x"]))
    return out


def best_threshold(preds) -> float:
    probs = np.concatenate([p[v] for _, p, _, v, _ in preds]) if preds else np.array([])
    truth = np.concatenate([y[v] for _, _, y, v, _ in preds]) if preds else np.array([])
    best, best_f1 = 0.5, -1.0
    for t in np.arange(0.1, 0.91, 0.05):
        f1 = segmentation_metrics(probs >= t, truth).f1 or 0.0
        if f1 > best_f1:
            best, best_f1 = float(round(t, 2)), f1
    return best


def baseline_metrics(preds) -> dict:
    """The live rule-based method on the same test pixels, for an honest comparison."""
    pr, tr = [], []
    for _, _, y, v, x in preds:
        pre_ndvi, post_ndvi = x[8], x[9]
        dmg = (pre_ndvi >= BASELINE_PRE_NDVI) & ((pre_ndvi - post_ndvi) >= BASELINE_DROP)
        pr.append(dmg[v])
        tr.append(y[v])
    m = segmentation_metrics(np.concatenate(pr), np.concatenate(tr)) if pr else None
    return m.as_dict() if m else {}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--batch", type=int, default=4)
    ap.add_argument("--crop", type=int, default=256)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument(
        "--imagenet", action="store_true", help="same as --encoder imagenet (kept for old commands)"
    )
    ap.add_argument("--encoder", choices=("random", "imagenet", "ssl4eo"), default="random")
    ap.add_argument("--ssl4eo-weights", help="SSL4EO-S12 Sentinel-2 ResNet-50 .pth (torchvision layout)")
    ap.add_argument("--val-frac", type=float, default=0.2)
    ap.add_argument("--test-frac", type=float, default=0.2)
    ap.add_argument("--dataset-version", default="cropdamage-bench-v1")
    ap.add_argument("--code-version", default="dev")
    args = ap.parse_args(argv)

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    entries = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    by_id = {e["sample_id"]: e for e in entries}
    splits = split_by_group(
        [Sample(e["sample_id"], e["region"], e["season"]) for e in entries],
        val_frac=args.val_frac,
        test_frac=args.test_frac,
    )
    train, val, test = ([by_id[s.sample_id] for s in splits[k]] for k in ("train", "val", "test"))
    if not train or not val or not test:
        raise SystemExit(f"split too small: train={len(train)} val={len(val)} test={len(test)}")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "splits.json").write_text(
        json.dumps({k: [s.sample_id for s in v] for k, v in splits.items()}, indent=1)
    )

    pos = float(np.mean([e["damaged_frac_of_labelled"] for e in train]))
    pos_weight = float(min(10.0, (1 - pos) / max(pos, 1e-3)))
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    encoder = "imagenet" if args.imagenet else args.encoder
    net = build_net(encoder, args.ssl4eo_weights).to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs)
    scaler = torch.amp.GradScaler(enabled=device.type == "cuda")
    loader = DataLoader(
        TileDataset(train, args.crop, augment=True),
        batch_size=args.batch,
        shuffle=True,
        drop_last=len(train) > args.batch,
    )
    print(
        json.dumps(
            {
                "device": str(device),
                "gpu": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
                "train": len(train),
                "val": len(val),
                "test": len(test),
                "pos_frac": round(pos, 4),
                "pos_weight": round(pos_weight, 2),
            }
        ),
        flush=True,
    )

    history, best_val, t0 = [], float("inf"), time.time()
    for epoch in range(args.epochs):
        net.train()
        losses = []
        for _ in range(max(1, 64 // max(len(train), 1))):  # several random crops per tile on tiny datasets
            for x, y, valid in loader:
                x, y, valid = x.to(device), y.to(device), valid.to(device)
                opt.zero_grad(set_to_none=True)
                with torch.autocast(
                    device_type=device.type, dtype=torch.float16, enabled=device.type == "cuda"
                ):
                    logits = net(x)
                loss = masked_loss(logits, y, valid, pos_weight)
                scaler.scale(loss).backward()
                scaler.step(opt)
                scaler.update()
                losses.append(loss.item())
        sched.step()
        net.eval()
        with torch.no_grad():
            vl = []
            for e in val:
                d = np.load(e["path"])
                x = torch.from_numpy(d["x"])[None].to(device)
                with torch.autocast(
                    device_type=device.type, dtype=torch.float16, enabled=device.type == "cuda"
                ):
                    lg = net(x)
                vl.append(
                    masked_loss(
                        lg,
                        torch.from_numpy(d["y"].astype("float32"))[None].to(device),
                        torch.from_numpy(d["valid"])[None].to(device),
                        pos_weight,
                    ).item()
                )
        val_loss = float(np.mean(vl))
        history.append(
            {"epoch": epoch, "train_loss": round(float(np.mean(losses)), 4), "val_loss": round(val_loss, 4)}
        )
        print(json.dumps(history[-1]), flush=True)
        if val_loss < best_val:
            best_val = val_loss
            torch.save(net.state_dict(), out / "checkpoint.pt")
    (out / "history.json").write_text(json.dumps(history, indent=1))

    net.load_state_dict(torch.load(out / "checkpoint.pt", map_location=device, weights_only=True))
    threshold = best_threshold(predict_probs(net, val, device))
    test_preds = predict_probs(net, test, device)
    samples = [EvalSample(e["sample_id"], e["region"], e["season"], p, y, v) for e, p, y, v, _ in test_preds]
    report = build_report(
        samples,
        threshold=threshold,
        model_version=f"unet-r50-{time.strftime('%Y%m%d')}",
        dataset_version=args.dataset_version,
        code_version=args.code_version,
        checkpoint_path=str(out / "checkpoint.pt"),
        label_protocol="CropDamage-Bench v1 labels: GFM flood extent / MODIS+dNBR burned area on "
        "cropland (satellite-derived, not field-verified)",
    )
    report["by_hazard"] = {}
    for hz in sorted({e.get("hazard") for e in test}):
        sub = [s for s, (e, *_rest) in zip(samples, test_preds, strict=True) if e.get("hazard") == hz]
        if sub:
            pr = np.concatenate([s.probs[s.valid] >= threshold for s in sub])
            tr = np.concatenate([s.truth[s.valid] for s in sub])
            report["by_hazard"][hz] = {"n_samples": len(sub), **segmentation_metrics(pr, tr).as_dict()}
    report["rule_based_baseline_same_test_pixels"] = baseline_metrics(test_preds)
    report["training"] = {
        "epochs": args.epochs,
        "train_tiles": len(train),
        "val_tiles": len(val),
        "test_tiles": len(test),
        "imagenet_init": encoder == "imagenet",
        "encoder_init": encoder,
        "encoder_weights_sha256": _sha256(args.ssl4eo_weights) if encoder == "ssl4eo" else None,
        "best_val_loss": round(best_val, 4),
        "minutes": round((time.time() - t0) / 60, 1),
        "device": str(device),
    }
    if len(test) < 30:
        report["limitations"].insert(
            0, f"PILOT ONLY: {len(test)} test tiles; metrics are not statistically reliable."
        )
    write_report(report, str(out / "evaluation_report.json"))
    print(
        json.dumps(
            {
                k: report[k]
                for k in (
                    "threshold",
                    "overall",
                    "rule_based_baseline_same_test_pixels",
                    "by_hazard",
                    "training",
                )
            },
            indent=1,
        )
    )


if __name__ == "__main__":  # pragma: no cover
    main()
