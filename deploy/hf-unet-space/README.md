---
title: AgriShield U-Net preview
emoji: 🌾
colorFrom: green
colorTo: yellow
sdk: gradio
sdk_version: 6.33.0
python_version: '3.12'
app_file: app.py
pinned: false
short_description: Experimental crop-damage U-Net for AgriShield AI
---

# AgriShield AI: experimental U-Net preview

This Space runs the U-Net (ResNet-50 encoder, SSL4EO-S12 initialisation) that AgriShield AI shows as an
**experimental comparison layer**. It is **not validated or approved**: its output is never used as evidence or to
decide a claim; a human reviewer decides.

- Called by the AgriShield worker through the Gradio API (`/gradio_api/call/predict`).
- Input: a sanitized `[10, H, W]` Sentinel-2 stack (pre/post B03, B04, B08, B11 reflectance, pre/post NDVI).
- Output: damage probabilities, the SHA-256 of the checkpoint used and the device (GPU or CPU).
- Test results of this checkpoint (91 tiles, CropDamage-Bench, grouped by event): IoU 0.57, F1 0.73, recall 0.91,
  precision 0.60; it over-predicts area by about 50 %. Report status: `pending_client_review`.

Settings: variable `MODEL_REPO` (private model repo with `checkpoint.pt`), secret `HF_TOKEN` (read access).
Source: `deploy/hf-unet-space/` in the AgriShield AI repository.
