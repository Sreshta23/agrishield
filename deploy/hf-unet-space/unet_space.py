"""U-Net (ResNet-50 encoder) inference for the AgriShield Hugging Face Space. Torch only, no Gradio.

The architecture between the BEGIN/END markers is a VERBATIM copy of backend/agrishield/ml/unet.py (a backend test
checks it), so the Space computes exactly what the local UNetPreviewModel computes.
"""

from __future__ import annotations

import copy
import hashlib

import numpy as np
import torch
from torch import nn
from torchvision.models import resnet50

IN_CHANNELS = 10  # pre/post B03 B04 B08 B11 + pre/post NDVI (backend/agrishield/ml/inputs.py)
MAX_SIDE = 2048


# --- BEGIN verbatim architecture ---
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


# --- END verbatim architecture ---


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_net(checkpoint: str) -> UNetResNet50:
    net = UNetResNet50()
    net.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=True))
    return net.eval()


def check_input(x: np.ndarray) -> np.ndarray:
    if (
        x.ndim != 3
        or x.shape[0] != IN_CHANNELS
        or not (0 < x.shape[1] <= MAX_SIDE and 0 < x.shape[2] <= MAX_SIDE)
    ):
        raise ValueError(f"expected [{IN_CHANNELS}, H, W] with H, W <= {MAX_SIDE}, got {x.shape}")
    return np.nan_to_num(x.astype("float32"), nan=0.0, posinf=0.0, neginf=0.0)


@torch.no_grad()
def predict_proba(net: UNetResNet50, x: np.ndarray, device: str) -> np.ndarray:
    """Same steps as UNetPreviewModel.predict_proba: pad to a multiple of 32 (min 64), sigmoid, crop."""
    _, h, w = x.shape
    ph, pw = max(64, -(-h // 32) * 32), max(64, -(-w // 32) * 32)
    padded = np.zeros((x.shape[0], ph, pw), dtype="float32")
    padded[:, :h, :w] = x
    t = torch.from_numpy(padded)[None].to(device)
    with torch.autocast(device_type=device, dtype=torch.float16, enabled=device == "cuda"):
        logits = net(t)
    return torch.sigmoid(logits.float())[0, 0, :h, :w].cpu().numpy().astype("float32")


def gpu_copy(net: UNetResNet50) -> UNetResNet50 | None:
    """A CUDA copy for the GPU path; the CPU original stays for the fallback."""
    try:
        return copy.deepcopy(net).to("cuda")
    except (RuntimeError, AssertionError):  # no CUDA build / no device
        return None
