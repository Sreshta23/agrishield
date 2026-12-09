"""The Hugging Face Space must run the same network and codec as the backend (vendored copies, no drift)."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPACE = ROOT / "deploy" / "hf-unet-space"

pytestmark = pytest.mark.skipif(not SPACE.exists(), reason="deploy/hf-unet-space not present")


def _architecture(text: str) -> str:
    start = text.index("class _Up(nn.Module):")
    end = (
        text.index("class UNetDamageModel:") if "class UNetDamageModel:" in text else text.index("# --- END")
    )
    return text[start:end].strip()


def test_space_architecture_is_a_verbatim_copy():
    backend = (ROOT / "backend" / "agrishield" / "ml" / "unet.py").read_text(encoding="utf-8")
    space = (SPACE / "unet_space.py").read_text(encoding="utf-8")
    assert _architecture(space) == _architecture(backend)


def test_space_codec_is_a_verbatim_copy():
    def body(p: Path) -> str:
        text = p.read_text(encoding="utf-8")
        return text[text.index("from __future__") :]

    assert body(SPACE / "codec.py") == body(ROOT / "backend" / "agrishield" / "ml" / "codec.py")


def test_space_input_channels_match_backend():
    from agrishield.ml.inputs import IN_CHANNELS

    assert f"IN_CHANNELS = {IN_CHANNELS}" in (SPACE / "unet_space.py").read_text(encoding="utf-8")
