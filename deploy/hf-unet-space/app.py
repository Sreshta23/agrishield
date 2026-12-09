"""AgriShield AI: EXPERIMENTAL U-Net crop-damage preview, served for the AgriShield worker.

Input: a sanitized [10, H, W] Sentinel-2 stack (codec text). Output: JSON with the damage probabilities, the SHA-256
of the checkpoint used (the worker refuses a mismatch with its evaluation report) and the device used.
GPU (ZeroGPU) when the daily quota allows; otherwise the same network on CPU. Not validated or approved:
comparison only, never evidence or a claim decision.

Space settings: variable MODEL_REPO (private model repo holding checkpoint.pt), secret HF_TOKEN (read access).
"""

from __future__ import annotations

import json
import logging
import os

import gradio as gr
import spaces
from codec import decode_array, encode_array
from huggingface_hub import hf_hub_download
from unet_space import check_input, gpu_copy, load_net, predict_proba, sha256_file

log = logging.getLogger("agrishield-unet")

CHECKPOINT = hf_hub_download(os.environ["MODEL_REPO"], "checkpoint.pt", token=os.environ.get("HF_TOKEN"))
CHECKPOINT_SHA256 = sha256_file(CHECKPOINT)
NET_CPU = load_net(CHECKPOINT)
NET_GPU = gpu_copy(NET_CPU)  # ZeroGPU: place on CUDA at start-up; a GPU is attached per call


@spaces.GPU(duration=30)
def _on_gpu(x):
    return predict_proba(NET_GPU, x, "cuda")


def predict(payload: str) -> str:
    x = check_input(decode_array(payload, max_bytes=16 * 1024 * 1024))
    device = "cpu"
    probs = None
    if NET_GPU is not None:
        try:
            probs, device = _on_gpu(x), "cuda"
        except Exception as exc:  # noqa: BLE001 - quota exhausted or no GPU free: fall back to CPU
            log.warning("GPU path unavailable, using CPU: %s", type(exc).__name__)
    if probs is None:
        probs = predict_proba(NET_CPU, x, "cpu")
    return json.dumps(
        {"probs": encode_array(probs), "checkpoint_sha256": CHECKPOINT_SHA256, "device": device}
    )


demo = gr.Interface(
    fn=predict,
    inputs=gr.Textbox(label="input stack (encoded)"),
    outputs=gr.Textbox(label="result (JSON)"),
    title="AgriShield AI: experimental U-Net preview",
    description="Called by the AgriShield worker. Experimental, not validated: comparison only, not evidence.",
    api_name="predict",
    flagging_mode="never",
)

if __name__ == "__main__":
    demo.queue(max_size=8, default_concurrency_limit=2).launch()
