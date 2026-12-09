# 13 — Model Card and Training/Inference Plan

## Status (plain statement)

- **In service (official area):** `spectral-change-baseline` 1.0.0, a rule-based NDVI-change heuristic (doc 12). It has **not been validated against field ground truth**, and **no accuracy claim is made**. Its confidence is an uncalibrated heuristic. Its agreement with CropDamage-Bench labels is reported below.
- **In service (separate evidence):** the dNBR burn-scar index (`pipeline/burn.py`, threshold 0.10 chosen on validation events). It never changes the official area.
- **In service (separate evidence):** the Sentinel-1 flood-water layer (`pipeline/sar_flood.py`, thresholds chosen on validation events). It never changes the official area.
- **Trained, not approved:** the Random Forest severity classifier (final run below; shown next to the area band in development, never replacing it) and the U-Net with ResNet-50 encoder (SSL4EO final run below). Both have `pending_client_review` reports and must not be used as evidence.
- torch is an optional extra of the backend environment; the U-Net tests run in the GPU environment `C:\agrishield-ml\.venv`.

## Inference gate

`DAMAGE_MODEL=unet-resnet50` is refused unless both of these are set:
- `MODEL_CHECKPOINT_PATH` (a checkpoint in protected storage);
- `MODEL_EVALUATION_REPORT` (a JSON report produced by `ml/evaluate.py`).

The report must have `approval.status = "approved"`, and its `checkpoint_sha256` must match the checkpoint. The code always writes `pending_client_review`; only the client's accountable reviewer may change it. The `predict` wiring for U-Net raises `ModelUnavailable` until band-stack inputs are connected in the worker. That is intentional: the step should only be finished alongside a real evaluation. Inference runs as the same bounded asynchronous worker job as the baseline.

## Required before any model is used as evidence (client decision 8)

1. **Label protocol:** what counts as "damaged". Labels come from field surveys and adjuster assessments, with dates, crop type, a damage definition and inter-annotator agreement.
2. **Splits:** group splits by geography (tile, district or field cluster) plus held-out seasons (`ml/splits.py`, which detects spatial leakage). No random pixel splits.
3. **Class imbalance:** weighted BCE plus Dice over valid pixels (`train.py`). The threshold is chosen on validation and reported on test only.
4. **Metrics** (`ml/metrics.py`, `ml/evaluate.py`):
   - IoU, F1, precision and recall;
   - affected-area error;
   - a per-sample IoU bootstrap 95 % CI;
   - calibration (ECE);
   - subgroup tables by region and season (and by crop and sensor once labelled).

   Subgroups with fewer than 30 samples are flagged.
5. **Acceptance criteria:** fixed *before* benchmarking, e.g. minimum IoU and maximum area error per subgroup. Alternative models (e.g. gradient-boosted per-pixel models, SAR-inclusive models) are compared only against those fixed criteria.
6. **Versioning:** dataset version, code version (git SHA), weights SHA-256, threshold and runtime versions. All of these are recorded in the evaluation report and copied into every assessment's provenance.
7. **Known gaps:**
   - the official area is optical-only, so persistent cloud blocks it; Sentinel-1 feeds the Random Forest and the separate flood-water layer;
   - NDVI change also captures harvest, irrigation and phenology;
   - 10 m pixels limit small-field accuracy.

## Intended use

Decision support for trained analysts and reviewers. It is not for automated claim decisions, and it is not for farmer-facing determinations without human review.

## Pilot training run (2026-12-06) and the experimental comparison layer

**Data.** CropDamage-Bench v1 (Adrah et al. 2026, CC-BY-4.0, doi:10.57967/hf/12035). Only two shards were used: `burnt-000000.tar` and `flooded-000000.tar`, both SHA-256 verified. `agrishield.ml.cropdamage` converted them into 42 tiles from 42 events. Three flood tiles were skipped because the dataset's QC marks their Sentinel-2 imagery unusable. The labels come from satellite products (GFM flood extent; MODIS and dNBR burned area), not from field surveys. Data is stored in `C:\agrishield-data` (outside the repo and OneDrive).

**Training.** `agrishield.ml.train` was run with an ImageNet-initialised encoder for 60 epochs on an RTX 4050 Laptop (6 GB), taking 6.6 min. The event-grouped split gave 20 train, 8 validation and 14 test tiles. The threshold, 0.35, was chosen on validation. Validation loss rose after the early epochs (overfitting), and the best checkpoint was kept.

**Test results (14 tiles, NOT statistically reliable):**

| Method | Precision | Recall | F1 | IoU | Area error |
|---|---|---|---|---|---|
| U-Net pilot | 0.61 | 0.88 | 0.72 | 0.56 | +46% |
| Rule baseline | 0.65 | 0.61 | 0.63 | 0.46 | −6% |

The pilot model flags far more damage than the labels support, so its area is unusable for claims. Burnt: 13 test tiles. Flooded: only 1. The evaluation report's status is `pending_client_review`.

**Data bug found.** Some source rasters contain ±inf. `nan_to_num` had turned these into 3.4e38, which produced NaN losses. Training and inference now share `agrishield.ml.inputs.sanitize_inputs`, which maps non-finite values to 0, clips reflectance and NDVI, and zeroes invalid pixels.

**Experimental comparison layer (development only).** Setting `ML_PREVIEW_CHECKPOINT` and `ML_PREVIEW_REPORT` makes the worker, if it has torch installed, run the unapproved model alongside the standard method:
- Config refuses this unless `APP_ENV=development`.
- The checkpoint must match the SHA-256 in its report.
- The output is a separate orange `ai_preview_mask` layer plus `metrics.parameters.experimental_ai`. It never changes the assessment's area, range, severity or model fields.
- A limitation line marks it as unvalidated, and the UI shows a dashed "EXPERIMENTAL AI comparison — not evidence" box.
- If the model fails to load or run, this is logged and the assessment still completes.
- On the synthetic fixture imagery, the pilot flagged 94% of the demo field (rule: 12.4 ha). That is a further sign the pilot does not transfer and must not be used as evidence.

## Burn-scar index (dNBR) evaluation (2026-12-08)

`python -m agrishield.ml.evaluate_burn` on CropDamage-Bench: 248 burnt chips (222 events) and 79 flooded chips; cropland pixels labelled damaged / undamaged. Whole events go either to threshold selection (112 events) or to test (110 events). Raw output: `docs/results/burn_dnbr_evaluation.json`.

| Method on burnt test events (12.3 M pixels) | Precision | Recall | F1 | IoU |
|---|---|---|---|---|
| Official NDVI rule (pre NDVI ≥ 0.35, drop ≥ 0.20) | 0.685 | 0.490 | 0.572 | 0.400 |
| dNBR ≥ 0.10 (threshold chosen on validation) | 0.695 | 0.886 | 0.779 | 0.638 |
| dNBR ≥ 0.10 with water guard (post NDWI < 0) | 0.695 | 0.885 | 0.779 | 0.638 |

- 35 % of labelled burnt pixels were **not green before the fire** (pre NDVI < 0.35): residue burnt after harvest. The NDVI rule cannot see these by design; the burn layer reports them separately as "residue", because burning stubble is not standing-crop loss.
- False alarms: on flooded chips the burn rule fires on 20 % of cropland pixels, 15 % with the water guard. The burn layer is therefore used in claim verification **only for fire claims**.
- **Caveat:** the burn labels come from MODIS burned-area / dNBR products, so a dNBR rule agreeing with them is partly circular. This is a consistency check, not field validation.

## Live real-event checks through Google Earth Engine (2026-12-08)

`scripts/real_event_demo.py` runs the full pipeline with live Sentinel-2/Sentinel-1 data on a labelled chip (about 2 600 ha) and scores it against the label pixel by pixel. Raw output: `docs/results/live_*.json`.

| Event | Scenes (Sentinel-2) | Observed | NDVI rule vs label (IoU) | Burn index vs label (IoU) |
|---|---|---|---|---|
| Punjab (Amritsar) crop fires, May 2025 | 2025-04-26 → 2025-05-16, 0 % cloud | 100 % | 0.035 (85 ha vs 2 241 ha labelled) | **0.887** (P 0.92, R 0.96) |
| Gujarat, Cyclone Biparjoy flood, June 2023 | 2023-05-30 → 2023-06-24 | 70 % | 0.001 (1.5 ha vs 1 440 ha labelled) | not applicable |

- **Punjab:** 92 % of the burnt area was residue (pre NDVI < 0.35, wheat already harvested). The burn layer finds the fire almost exactly; the NDVI rule correctly reports little standing-crop loss. Claim verification flags a claim for the full labelled area as `burn_mostly_residue` (major inconsistency): the satellite shows a burn, but on harvested fields.
- **Gujarat:** the labelled flooded cropland had a median pre-event NDVI of 0.13 (fields not yet sown), and by the 24 June scene only 4 % of it still showed open water (MNDWI > 0). Sentinel-1 showed only a weak change (VV drop > 3 dB on 31 % of flooded vs 17 % of dry pixels). The label is a flood extent, not crop loss; there was no standing crop to lose. The verdict is `inconclusive` because only 70 % of the area was observed cloud-free.
- Lesson: labels "damaged cropland" ≠ insured standing-crop loss. Both events show why the system reports the cause (burn, residue, water) separately and leaves the decision to the reviewer.

## U-Net with SSL4EO-S12 encoder (final run, 2026-12-08)

`python -m agrishield.ml.train --encoder ssl4eo` on all 420 tiles. The encoder starts from SSL4EO-S12 MoCo weights (ResNet-50 pretrained on 13-band Sentinel-2, CC-BY-4.0, SHA-256 df8b932e...). Each of our bands takes its matching first-layer filters. Training: 30 epochs, 22.6 min on an RTX 4050 Laptop. The split is grouped by event: 235 train, 94 validation and 91 test tiles. The threshold (0.35) was chosen on validation. Checkpoint SHA-256 b7bc094c...; report `C:/agrishield-data/runs/unet-ssl4eo-v1/evaluation_report.json`, status `pending_client_review`.

| Test (91 tiles, 14.3 M pixels) | Precision | Recall | F1 | IoU | Area error |
|---|---|---|---|---|---|
| Official NDVI rule (same pixels) | 0.66 | 0.47 | 0.55 | 0.38 | −29 % |
| **U-Net SSL4EO** | 0.60 | 0.91 | **0.73** | **0.57** | +50 % |
| U-Net pilot (ImageNet, 42 tiles, 14 test tiles; not comparable) | 0.61 | 0.88 | 0.72 | 0.56 | +46 % |

- Per-sample IoU mean 0.50 (95 % CI 0.44–0.56). Calibration ECE 0.088.
- By hazard: fires IoU 0.58 (61 tiles), floods IoU 0.51 (30 tiles).
- **The U-Net over-predicts:** it finds 91 % of labelled damage but flags 50 % more area than the labels. It must not set a claim area. It is useful as a map of *where* to look, next to the rule.
- An ImageNet-initialised run on the same 420-tile split has not been done, so this run alone does not show that SSL4EO beats ImageNet.
- It stays in the development-only experimental comparison layer (orange, "not evidence") until a reviewer approves its report.

## Sentinel-1 flood-water layer evaluation (2026-12-08)

`python -m agrishield.ml.evaluate_sar_flood`: 152 flooded tiles with Sentinel-1 (142 events; 78 for threshold selection, 64 for test) and 242 burnt tiles for false alarms. Raw output: `docs/results/sar_flood_evaluation.json`.

| Method on flood test events (3.1 M labelled pixels) | Precision | Recall | F1 | IoU |
|---|---|---|---|---|
| Official NDVI rule | 0.394 | 0.222 | 0.284 | 0.165 |
| Sentinel-1: VV drop ≥ 1 dB and post VV ≤ −15 dB (chosen on validation) | 0.794 | 0.596 | 0.681 | 0.516 |

- False alarms: the rule fires on 22 % of burnt-tile pixels (burnt ground also darkens in radar), so it is used in claim verification **only for flood, cyclone and storm claims**.
- **Caveat:** the flood labels are GFM, itself a Sentinel-1 product, so this is partly circular, like the burn check.

## Random Forest severity classifier (final run, 2026-12-08)

`python -m agrishield.ml.train_rf` on all 420 converted tiles (381 events, 248 burnt + 172 flooded; 394 with Sentinel-1). Patches are 32 px (320 m); the label is the severity band of the labelled damaged share. The split is grouped by event: 81 test events. Hyperparameters were chosen on validation (best: depth 8, min leaf 5, 500 trees). Training took 13.9 min on CPU. Report: `C:/agrishield-data/runs/rf-v1/evaluation_report.json`, status `pending_client_review`.

| Test (same 13 525 patches, 76 events with SAR) | Macro-F1 (95 % event-bootstrap CI) | Accuracy | Weighted κ (QWK) | Within one class |
|---|---|---|---|---|
| Rule baseline (NDVI rule share → band) | 0.270 (0.24–0.30) | 0.41 | 0.29 | 60 % |
| RF optical only | 0.347 | — | — | — |
| **RF optical + Sentinel-1** | **0.385 (0.34–0.42)** | 0.54 | 0.57 | 77 % |

- By hazard (optical + SAR): floods macro-F1 0.50, QWK 0.81; fires macro-F1 0.29, QWK 0.35.
- Per class: "none" and "severe" are learnt (F1 0.56 and 0.74); "low" and "moderate" are not (F1 0.18 and 0.15). Read the output as "little / partial / heavy" damage, not as five reliable levels.
- The most useful features are post-event VV backscatter, NDMI change and post-event NDVI.
- Enabled in development (`RF_SEVERITY_MODEL`, `RF_SEVERITY_REPORT`): shown as probabilities next to the area band with the approval status. It never changes the official severity.

## Random Forest severity classifier (smoke run, 2026-12-06)

`python -m agrishield.ml.train_rf` on 42 chips (2 shards), 32 px patches, event-grouped split (14 test events), labels = severity band of the labelled damaged share. Test macro-F1: optical 0.195 (accuracy 0.386), optical + Sentinel-1 0.236 (accuracy 0.395), rule baseline on the same patches 0.222 (accuracy 0.363). Adding SAR helped, but all three are weak because of the small dataset. The final run on about 420 chips (`C:\agrishield-data\v2a` + remaining shards) is pending; until then `RF_SEVERITY_MODEL` is unset and no RF output appears in assessments.
