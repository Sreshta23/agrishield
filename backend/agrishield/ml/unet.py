"""U-Net with a ResNet-50 encoder: BASELINE architecture, not a proven model.

Requires the optional `ml` extra (torch, torchvision). Inference refuses to run unless an evaluation
report marked as approved by the client accompanies the checkpoint (see docs/13_model_card.md).
Input: 10 channels = pre/post [B03, B04, B08, B11] reflectance + pre/post NDVI. Output: damage logit.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

try:
    import torch
    from torch import nn
    from torchvision.models import resnet50
except ImportError as exc:  # pragma: no cover - exercised only without the ml extra
    raise ImportError("Install the optional ML dependencies: uv sync --extra ml") from exc

from ..pipeline.inference.base import ModelUnavailable, Prediction
from ..pipeline.preprocess import Features
from .inputs import IN_CHANNELS, stack_inputs  # noqa: F401  (re-exported for callers)


class _Up(nn.Module):
    def __init__(self, in_ch: int, skip_ch: int, out_ch: int):
        super().__init__()
        self.up = nn.Upsample(scale_factor=2, mode="bilinear", align_corners=False)
        self.conv = nn.Sequential(
            nn.Conv2d(in_ch + skip_ch, out_ch, 3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch),
            nn.ReLU(True),
            nn.Conv2d(out_ch, out_ch, 3, padding=1, bias=False),
            nn.BatchNorm2d(out_ch),
            nn.ReLU(True),
        )

    def forward(self, x, skip):
        x = self.up(x)
        if x.shape[-2:] != skip.shape[-2:]:
            x = nn.functional.interpolate(x, size=skip.shape[-2:], mode="bilinear", align_corners=False)
        return self.conv(torch.cat([x, skip], dim=1))


class UNetResNet50(nn.Module):
    def __init__(self, in_channels: int = IN_CHANNELS):
        super().__init__()
        enc = resnet50(weights=None)  # no implicit download; pretrained weights are an explicit choice
        enc.conv1 = nn.Conv2d(in_channels, 64, 7, stride=2, padding=3, bias=False)
        self.stem = nn.Sequential(enc.conv1, enc.bn1, enc.relu)  # /2, 64
        self.pool = enc.maxpool  # /4
        self.l1, self.l2, self.l3, self.l4 = (
            enc.layer1,
            enc.layer2,
            enc.layer3,
            enc.layer4,
        )  # 256,512,1024,2048
        self.d4 = _Up(2048, 1024, 512)
        self.d3 = _Up(512, 512, 256)
        self.d2 = _Up(256, 256, 128)
        self.d1 = _Up(128, 64, 64)
        self.head = nn.Sequential(
            nn.Upsample(scale_factor=2, mode="bilinear", align_corners=False), nn.Conv2d(64, 1, 1)
        )

    def forward(self, x):
        s0 = self.stem(x)
        s1 = self.l1(self.pool(s0))
        s2 = self.l2(s1)
        s3 = self.l3(s2)
        s4 = self.l4(s3)
        y = self.d1(self.d2(self.d3(self.d4(s4, s3), s2), s1), s0)
        y = self.head(y)
        return nn.functional.interpolate(y, size=x.shape[-2:], mode="bilinear", align_corners=False)


class UNetDamageModel:
    method = "unet-resnet50-segmentation"
    name = "unet-resnet50"

    def __init__(self, net: UNetResNet50, version: str, dataset_version: str, threshold: float):
        self.net = net.eval()
        self.version = version
        self.dataset_version = dataset_version
        self.threshold = threshold

    @classmethod
    def load(cls, checkpoint: str, evaluation_report: str) -> UNetDamageModel:
        report = json.loads(Path(evaluation_report).read_text(encoding="utf-8"))
        if report.get("approval", {}).get("status") != "approved":
            raise ModelUnavailable("model evaluation report is not approved")
        digest = hashlib.sha256(Path(checkpoint).read_bytes()).hexdigest()
        if digest != report.get("checkpoint_sha256"):
            raise ModelUnavailable("checkpoint does not match the evaluated checkpoint")
        net = UNetResNet50()
        net.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=True))
        return cls(net, report["model_version"], report["dataset_version"], float(report["threshold"]))

    def predict(self, pre: Features, post: Features, observed: np.ndarray) -> Prediction:  # pragma: no cover
        raise ModelUnavailable(
            "U-Net inference requires band inputs; wire stack_inputs in the worker before use"
        )


class UNetPreviewModel:
    """EXPERIMENTAL side-by-side layer for local development (ML_PREVIEW_CHECKPOINT).

    Unlike ``UNetDamageModel`` it does not require an approved evaluation report, so its output must
    never become the assessment's figures: the pipeline stores it as a separate, labelled layer only.
    The checkpoint must still match the checksum recorded in its evaluation report.
    """

    name = "unet-resnet50-preview"

    def __init__(self, net: UNetResNet50, report: dict, device: str):
        self.net = net.eval()
        self.version = str(report.get("model_version", "unknown"))
        self.dataset_version = str(report.get("dataset_version", "unknown"))
        self.threshold = float(report["threshold"])
        self.approval_status = str((report.get("approval") or {}).get("status", "unknown"))
        overall = report.get("overall") or {}
        self.test_metrics = {
            k: overall.get(k) for k in ("precision", "recall", "f1", "iou", "area_error_fraction")
        }
        self.test_samples = int(report.get("n_samples") or 0)
        self.device = device

    @classmethod
    def load(cls, checkpoint: str, evaluation_report: str) -> UNetPreviewModel:
        report = json.loads(Path(evaluation_report).read_text(encoding="utf-8"))
        digest = hashlib.sha256(Path(checkpoint).read_bytes()).hexdigest()
        if digest != report.get("checkpoint_sha256"):
            raise ModelUnavailable("preview checkpoint does not match its evaluation report")
        if not 0 < float(report.get("threshold", 0)) < 1:
            raise ModelUnavailable("preview evaluation report has no valid threshold")
        device = "cuda" if torch.cuda.is_available() else "cpu"
        net = UNetResNet50()
        net.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=True))
        return cls(net.to(device), report, device)

    @torch.no_grad()
    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        """x: sanitized [10, H, W] stack -> damage probability [H, W] (float32)."""
        _, h, w = x.shape
        ph, pw = max(64, -(-h // 32) * 32), max(64, -(-w // 32) * 32)  # encoder downsamples by 32
        padded = np.zeros((x.shape[0], ph, pw), dtype="float32")  # 0 = the no-data encoding used in training
        padded[:, :h, :w] = x
        t = torch.from_numpy(padded)[None].to(self.device)
        with torch.autocast(device_type=self.device, dtype=torch.float16, enabled=self.device == "cuda"):
            logits = self.net(t)
        return torch.sigmoid(logits.float())[0, 0, :h, :w].cpu().numpy().astype("float32")
