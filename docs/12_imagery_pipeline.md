# 12 — Geospatial and Imagery Pipeline

Code: `backend/agrishield/pipeline/`, `services/geometry.py`, `worker.py`. Version: `assessment-pipeline/1.0.0`.

## Field geometry (`services/geometry.py`)

The input is a GeoJSON Polygon or MultiPolygon (or a single Feature wrapping one) in WGS84, in lon/lat order. The API rejects FeatureCollections; the UI unwraps a collection only if it contains exactly one feature.
- Rejected:
  - an explicit non-WGS84 `crs`;
  - coordinates out of range;
  - **swapped lat/lon**, which is detected and reported;
  - unclosed rings;
  - self-intersections and invalid geometry (with the shapely reason);
  - antimeridian crossing;
  - more than 5 000 vertices;
  - an area under 100 m² or over 10 000 ha (100 km²).
- Fields over 500 ha are flagged for review.
- Area is **geodesic** on the WGS84 ellipsoid (`pyproj.Geod`) and stored with `area_method = geodesic-wgs84-pyproj`. Bbox and centroid are stored too.
- After a claim leaves draft, the boundary is locked (409 `field_locked`).

## Acquisition (provider interface: `providers/base.py`)

Providers implement `search(boundary, window, max_cloud)` and `fetch(scene, boundary)`. They return scene metadata and bands B03/B04/B08/B11 plus the SCL mask. Errors are typed:
- `provider_unavailable` (transient → retry);
- `provider_quota` (retry later);
- `provider_permanent`;
- `no_eligible_imagery`.

Two providers exist:

**`earthengine` (real data, `providers/earthengine.py`).** Uses the Google Earth Engine Python API with the Cloud project in `GEE_PROJECT` (local login via `earthengine authenticate`, or a service-account key in `GEE_SERVICE_ACCOUNT_KEY`).
- Search: `COPERNICUS/S2_SR_HARMONIZED` (Sentinel-2 L2A) over the field, filtered by date window and `CLOUDY_PIXEL_PERCENTAGE ≤ max_cloud_pct`, at most 50 scenes.
- Fetch: B03, B04, B08, B11, B12 and SCL with `ee.data.computePixels` on a 10 m UTM grid snapped to whole pixels around the field (+100 m margin, max 2 048 px a side). Reflectance = DN / 10 000; DN 0 is no data.
- SAR: the `COPERNICUS/S1_GRD` IW acquisition with VV and VH that is closest in time to the optical scene (within 12 days), fetched on the same grid (dB). If none exists the run is optical-only and says so in the scene notes.
- Errors are mapped to the typed provider errors: quota → `provider_quota_exceeded` (retry later), timeouts → `provider_unavailable` (retry), missing assets → `no_eligible_imagery`, anything else → `provider_rejected`.
- `flask --app agrishield gee check` authenticates and lists scenes over a small test area.
- Tested without network through a fake client (`tests/test_unit_earthengine.py`); the live client must be checked once with the client's project.

**`fixture` (synthetic, dev/test only).** It generates deterministic Sentinel-2-like scenes, flagged `synthetic: true` everywhere, for these scenarios:
- `damage`, `no_damage`;
- `partial` (cloud over part of the field);
- `cloudy`;
- `no_imagery`;
- `transient_error`;
- `crs_mismatch` (a scene delivered in Web Mercator).

Any further provider (Copernicus Data Space, Planetary Computer or commercial) must implement the same interface and record its source IDs, processing baseline and licence. Earth Engine use for a commercial insurer needs a commercial Earth Engine licence (decision 7). The configuration refuses `IMAGERY_PROVIDER=fixture` in production.

Scene selection takes the least-cloudy eligible scene in each window, with `max_cloud_pct` defaulting to 40. Pre and post windows must not overlap.

## Preprocessing (`preprocess.py`)

- Each field has a common 10 m UTM grid (the zone chosen from its centroid).
- Scenes in another CRS or grid are reprojected (`rasterio.warp.reproject`): bilinear for reflectance, nearest for SCL. This is recorded as a limitation.
- Valid pixels:
  - inside the field (rasterized);
  - finite reflectance in the plausible range −0.05 to 1.5;
  - not SCL no-data, saturated, cloud shadow, cloud (medium/high), cirrus or snow.
- Features: NDVI, NDMI and NDWI.
- If the valid coverage of the field is below **50 %** in either scene, the job fails with `insufficient_valid_coverage` instead of guessing.

## Damage estimate (`inference/baseline.py`, `assessment.py`)

`SpectralChangeBaseline` 1.0.0, a transparent heuristic rather than a trained model:
- A pixel is a candidate when its pre NDVI is at least 0.35 and NDVI drops by at least 0.20.
- Area bounds come from a ±0.05 threshold sensitivity analysis. The upper bound also assumes **every unobserved field pixel might be damaged**.
- Confidence is `0.8 × (1 − ambiguous share)`, labelled `heuristic_uncalibrated`. It is not a probability.
- Affected area is the count of damaged valid pixels × the pixel area in m². When the field is small relative to the pixels, the rasterization error against the geodesic area is reported.
- Severity, by affected share of the field:

  | Share | Severity |
  |---|---|
  | < 5 % | none |
  | < 20 % | low |
  | < 40 % | moderate |
  | < 70 % | high |
  | otherwise | severe |

  These bands are placeholders until the client confirms them.
- Limitations are generated per run:
  - partial coverage;
  - reprojection;
  - small field;
  - scenes more than 60 days apart;
  - synthetic data.

## Machine-learning severity (Random Forest) and damage zones (OpenCV)

- **Random Forest** (`ml/severity_rf.py`, trained by `ml/train_rf.py`): summarises NDVI, NDMI, NDWI and SWIR change over the observed field pixels (plus VV, VH and cross-ratio change when Sentinel-1 is present) and predicts none / low / moderate / high / severe with class probabilities. It is stored as `metrics.parameters.rf_severity` next to the area band and never replaces it; disagreement adds a limitation line for the reviewer. See doc 13 for training data and test results.
- **Damage zones** (`pipeline/postprocess.py`): OpenCV groups damaged pixels into 8-connected zones and traces their outlines. The summary (`metrics.damage_zones`: count, largest, mean) and a WGS84 GeoJSON (`damage_zones.geojson`, the 50 largest zones) are stored with the assessment and can be shown on the map.
- An OpenCV morphological cleanup of the mask (opening, closing, removing patches under 4 px) was **evaluated and not adopted**: on 42 CropDamage-Bench tiles it lowered IoU from 0.360 to 0.356 and increased the area underestimate (−20.6 % → −22.3 %). `clean_mask` is kept for experiments only.

## Burn scars (dNBR, `pipeline/burn.py`)

- NBR = (B08 − B12) / (B08 + B12); dNBR = NBR before − NBR after. A pixel is burnt when dNBR ≥ 0.10 and the post-event surface is not water (NDWI < 0).
- Burnt pixels are split into **standing crop** (pre NDVI ≥ 0.35: crop loss) and **residue** (pre NDVI < 0.35: usually stubble burnt after harvest, not standing-crop loss).
- Stored as `metrics.burn`, a `burn_mask.tif` (0/1/2/255) and a `burn_scars.png` map layer (red = standing crop, amber = residue). A limitation line is added when residue dominates. It never changes the official damaged area.
- Providers without B12 (the synthetic fixture) report `status: unavailable`.
- Evaluation and live checks: doc 13.

## Flood water from Sentinel-1 (`pipeline/sar_flood.py`)

- A pixel is flooded when VV backscatter dropped by ≥ 1 dB between the Sentinel-1 passes matched to the two optical scenes and the post-event VV is ≤ −15 dB (open water is dark). It works through clouds.
- Flooded pixels are split into **standing crop** (pre NDVI ≥ 0.35) and **other ground** (bare, fallow or not seen optically).
- Stored as `metrics.sar_flood`, `sar_flood_mask.tif` and a `sar_flood.png` map layer (dark blue = crop, light blue = other). It never changes the official area. No SAR for both dates gives `status: unavailable`.

## Outputs and provenance

- Per job: deterministic GeoTIFFs (pre/post NDVI, damage mask with values 0/1/2/255) and WGS84 PNG previews with bounds.
- Each output is stored as an artifact with its SHA-256 and linked to the job.
- `satellite_acquisitions` records the provider, platform, source ID, acquisition time, processing baseline, cloud %, valid coverage %, footprint and the provider's provenance.
- `damage_assessments` stores model name, version, dataset version, code version, parameters, metrics, the uncertainty block and limitations. Each new run is a new version; results are immutable.

Tested (`test_unit_pipeline_observability.py`, `test_api_jobs_storage_contract.py`):
- every fixture scenario;
- malformed geometry;
- CRS mismatch: same area within tolerance;
- byte-identical outputs on repeat runs;
- retries and backoff, permanent failures, lease reclaim without duplicate results.

## Measured cost (local laptop, fixture provider, single process)

| Field | Time | Peak Python memory |
|---|---|---|
| 29 ha | 0.42 s | 2.8 MB |
| 463 ha | 0.30 s | 10 MB |
| 2 896 ha | 1.24 s | 59 MB |

This excludes network download time, which dominates with a real provider. Re-measure once a provider is connected.
