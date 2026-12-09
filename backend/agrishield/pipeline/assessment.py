"""Damage assessment pipeline: search → fetch → align → mask → features → model → area → artifacts.

`compute_assessment` is pure (no DB) so it can be tested and reproduced in isolation.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
from rasterio.transform import array_bounds
from rasterio.warp import transform_bounds

from ..ml.inputs import stack_inputs
from ..ml.severity import SEVERITY_BANDS, severity_for  # noqa: F401  (re-exported)
from ..services.geometry import geodesic_area_m2, to_shape
from .burn import burn_layers, burn_preview, burn_stats
from .inference.base import DamageModel, ModelUnavailable
from .postprocess import damage_zones
from .preprocess import Grid, align_to, compute_features, field_mask
from .providers.base import ImageryProvider, NoImageryError, ProviderError, SceneRef
from .render import AI_PREVIEW_RGBA, MASK_NODATA, geotiff_bytes, mask_preview, ndvi_preview
from .sar_flood import flood_layers, flood_preview, flood_stats

log = logging.getLogger(__name__)

PIPELINE_VERSION = "assessment-pipeline/1.0.0"
MIN_VALID_COVERAGE = 0.5  # below this fraction of field pixels observed in either scene => fail
PARTIAL_COVERAGE_WARN = 0.9


class InsufficientCoverage(ProviderError):
    code = "insufficient_valid_coverage"


@dataclass
class OutputFile:
    name: str
    kind: str
    media_type: str
    data: bytes
    description: str
    bounds: list[list[float]] | None = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass
class SceneSummary:
    ref: SceneRef
    valid_coverage_pct: float
    footprint_bbox: list[float]
    quality_flags: dict[str, Any]
    alignment: dict[str, Any]


@dataclass
class AssessmentComputation:
    pre: SceneSummary
    post: SceneSummary
    field_area_m2: float
    field_area_pixels_m2: float
    observed_area_m2: float
    affected_area_m2: float
    affected_low_m2: float
    affected_high_m2: float
    affected_fraction: float
    severity: str
    confidence: float
    uncertainty: dict[str, Any]
    limitations: list[str]
    metrics: dict[str, Any]
    summary: str
    outputs: list[OutputFile] = field(default_factory=list)
    parameters: dict[str, Any] = field(default_factory=dict)


def _select(scenes: list[SceneRef], prefer_latest: bool) -> SceneRef:
    # Lowest scene cloud cover first; ties broken by proximity to the event.
    key = (
        (lambda s: (s.cloud_cover_pct or 0.0, -s.acquired_at.timestamp()))
        if prefer_latest
        else (lambda s: (s.cloud_cover_pct or 0.0, s.acquired_at.timestamp()))
    )
    return sorted(scenes, key=key)[0]


def compute_assessment(
    boundary: dict[str, Any],
    pre_window: tuple[date, date],
    post_window: tuple[date, date],
    max_cloud_pct: float,
    provider: ImageryProvider,
    model: DamageModel,
    preview_model: Any = None,
    severity_model: Any = None,
) -> AssessmentComputation:
    if hasattr(provider, "mark_post_window"):
        provider.mark_post_window(post_window[0])  # type: ignore[attr-defined]
    pre_refs = provider.search(boundary, pre_window[0], pre_window[1], max_cloud_pct)
    post_refs = provider.search(boundary, post_window[0], post_window[1], max_cloud_pct)
    if not pre_refs:
        raise NoImageryError("no eligible pre-event imagery in the requested window")
    if not post_refs:
        raise NoImageryError("no eligible post-event imagery in the requested window")
    pre_ref, post_ref = _select(pre_refs, prefer_latest=True), _select(post_refs, prefer_latest=False)

    pre_scene = provider.fetch(pre_ref, boundary)
    post_scene = provider.fetch(post_ref, boundary)
    if not pre_scene.crs.is_projected:
        raise ProviderError("reference scene must be in a projected metric CRS", code="unsupported_crs")
    grid = Grid(crs=pre_scene.crs, transform=pre_scene.transform, shape=pre_scene.shape)
    pre_aligned, pre_align = align_to(pre_scene, grid)
    post_aligned, post_align = align_to(post_scene, grid)

    in_field = field_mask(boundary, grid)
    n_field = int(in_field.sum())
    if n_field == 0:
        raise ProviderError("field does not intersect the imagery grid", code="aoi_outside_imagery")
    pre_f, post_f = compute_features(pre_aligned), compute_features(post_aligned)
    pre_cov = float((pre_f.valid & in_field).sum()) / n_field
    post_cov = float((post_f.valid & in_field).sum()) / n_field
    if pre_cov < MIN_VALID_COVERAGE or post_cov < MIN_VALID_COVERAGE:
        raise InsufficientCoverage(
            f"valid (cloud-free, observed) field coverage too low: pre {pre_cov:.0%}, post {post_cov:.0%}; "
            f"minimum {MIN_VALID_COVERAGE:.0%}"
        )
    observed = in_field & pre_f.valid & post_f.valid
    prediction = model.predict(pre_f, post_f, observed)

    pa = grid.pixel_area_m2
    field_geodesic = geodesic_area_m2(to_shape(boundary))
    field_px_area = n_field * pa
    observed_area = float(observed.sum()) * pa
    unobserved_area = field_px_area - observed_area
    affected = float((prediction.damaged & observed).sum()) * pa
    low = float((prediction.damaged_low & observed).sum()) * pa
    high = float((prediction.damaged_high & observed).sum()) * pa + unobserved_area
    low, high = min(low, affected), max(high, affected)
    fraction = min(1.0, affected / field_px_area)
    severity = severity_for(fraction)
    rasterization_error = abs(field_px_area - field_geodesic) / field_geodesic

    limitations = list(prediction.limitations)
    if min(pre_cov, post_cov) < PARTIAL_COVERAGE_WARN:
        limitations.append(
            f"Partial observation: {1 - observed_area / field_px_area:.0%} of the field was cloud-covered or "
            "outside the imagery; the upper area bound assumes it could all be damaged."
        )
    if pre_align["reprojected"] or post_align["reprojected"]:
        limitations.append(
            "Imagery was reprojected to a common grid; edge pixels may be affected by resampling."
        )
    if rasterization_error > 0.05:
        limitations.append(
            f"Field is small relative to the {abs(grid.transform.a):.0f} m pixel size; "
            f"pixel-based field area differs from the geodesic area by {rasterization_error:.0%}."
        )
    days_between = (post_ref.acquired_at - pre_ref.acquired_at).days
    if days_between > 60:
        limitations.append(
            f"Pre and post scenes are {days_between} days apart; seasonal change may be included."
        )

    synthetic = bool(getattr(provider, "synthetic", False))
    if synthetic:
        limitations.insert(0, "SYNTHETIC TEST DATA: imagery was generated locally and is not real evidence.")

    # Mask raster: 0 observed/no damage, 1 damage, 2 unobserved within field, 255 outside field.
    mask = np.full(grid.shape, MASK_NODATA, dtype="uint8")
    mask[in_field] = 2
    mask[observed] = 0
    mask[observed & prediction.damaged] = 1
    pre_ndvi = np.where(np.isfinite(pre_f.ndvi), pre_f.ndvi, np.nan).astype("float32")
    post_ndvi = np.where(np.isfinite(post_f.ndvi), post_f.ndvi, np.nan).astype("float32")
    pre_png, bounds = ndvi_preview(np.where(pre_f.valid, pre_ndvi, np.nan), grid)
    post_png, _ = ndvi_preview(np.where(post_f.valid, post_ndvi, np.nan), grid)
    mask_png, _ = mask_preview(mask, grid)
    outputs = [
        OutputFile(
            "pre_ndvi.tif",
            "raster",
            "image/tiff",
            geotiff_bytes(pre_ndvi, grid, np.nan, "pre-event NDVI"),
            "Pre-event NDVI (float32)",
        ),
        OutputFile(
            "post_ndvi.tif",
            "raster",
            "image/tiff",
            geotiff_bytes(post_ndvi, grid, np.nan, "post-event NDVI"),
            "Post-event NDVI (float32)",
        ),
        OutputFile(
            "damage_mask.tif",
            "mask",
            "image/tiff",
            geotiff_bytes(mask, grid, MASK_NODATA, "0=no damage,1=damage,2=unobserved,255=outside"),
            "Candidate damage mask",
        ),
        OutputFile("pre_ndvi.png", "preview", "image/png", pre_png, "Pre-event NDVI", bounds),
        OutputFile("post_ndvi.png", "preview", "image/png", post_png, "Post-event NDVI", bounds),
        OutputFile(
            "damage_mask.png",
            "preview",
            "image/png",
            mask_png,
            "Candidate damage (magenta), unobserved (grey hatch)",
            bounds,
        ),
    ]

    rf_severity = None
    if severity_model is not None:
        rf_severity = _rf_severity(severity_model, pre_aligned, post_aligned, observed, severity)
        if rf_severity.get("status") == "ok" and not rf_severity["agrees_with_area_band"]:
            limitations.append(
                f"The Random Forest severity classifier predicts '{rf_severity['severity']}' while the "
                f"damaged-area band is '{severity}'; a reviewer should check this field closely."
            )

    burn_layer = burn_layers(pre_f, post_f, observed)
    burn = burn_stats(burn_layer, pre_f, post_f, pa)
    if burn_layer is not None:
        burn_png, _ = burn_preview(burn_layer, grid)
        outputs += [
            OutputFile(
                "burn_mask.tif",
                "mask",
                "image/tiff",
                geotiff_bytes(
                    burn_layer, grid, MASK_NODATA, "0=not burnt,1=burnt standing crop,2=burnt residue"
                ),
                "Burn scars from dNBR",
            ),
            OutputFile(
                "burn_scars.png",
                "preview",
                "image/png",
                burn_png,
                "Burn scars (dNBR): red = standing crop, amber = residue after harvest",
                bounds,
            ),
        ]
        if burn["burnt_residue_m2"] >= max(10_000.0, burn["burnt_standing_crop_m2"]):
            limitations.append(
                f"{burn['burnt_residue_m2'] / 10_000:.2f} ha burnt on ground that was not green before the event "
                "(likely crop residue burnt after harvest); this is shown separately and is not counted as "
                "standing-crop loss."
            )

    flood_layer = flood_layers(pre_aligned.sar, post_aligned.sar, pre_f, in_field)
    flood = flood_stats(
        flood_layer,
        pa,
        [
            (s.sar_ref.metadata or {}).get("days_from_optical") if s.sar_ref else None
            for s in (pre_scene, post_scene)
        ],
    )
    if flood_layer is not None:
        flood_png, _ = flood_preview(flood_layer, grid)
        outputs += [
            OutputFile(
                "sar_flood_mask.tif",
                "mask",
                "image/tiff",
                geotiff_bytes(
                    flood_layer, grid, MASK_NODATA, "0=dry,1=flooded standing crop,2=flooded other"
                ),
                "Flood water from Sentinel-1 VV change",
            ),
            OutputFile(
                "sar_flood.png",
                "preview",
                "image/png",
                flood_png,
                "Flood water (Sentinel-1 SAR): dark blue = standing crop, light blue = other ground",
                bounds,
            ),
        ]

    zone_stats, zones_geojson = damage_zones(observed & prediction.damaged, grid)
    outputs.append(
        OutputFile(
            "damage_zones.geojson",
            "mask",
            "application/geo+json",
            json.dumps(zones_geojson, sort_keys=True, separators=(",", ":")).encode(),
            f"Damage zones (largest {zone_stats['zones_in_geojson']} of {zone_stats['zone_count']}), WGS84",
        )
    )

    experimental_ai = None
    if preview_model is not None:
        experimental_ai, ai_outputs = _experimental_ai_layer(
            preview_model, pre_f, post_f, pre_aligned.bands, post_aligned.bands, observed, in_field, grid
        )
        outputs += ai_outputs
        limitations.append(
            "An EXPERIMENTAL, unvalidated AI layer (orange) is attached for comparison only. It was not "
            "approved for evidence use and does not change the area, severity or range reported here."
        )

    uncertainty = {
        "affected_area_interval_m2": [round(low, 2), round(high, 2)],
        "interval_method": "threshold sensitivity (±0.05 NDVI) plus all unobserved field area in the upper bound",
        "unobserved_area_m2": round(unobserved_area, 2),
        "observed_fraction": round(observed_area / field_px_area, 4),
        "pixel_size_m": abs(grid.transform.a),
        "rasterization_area_error_fraction": round(rasterization_error, 4),
        "confidence_kind": prediction.confidence_kind,
    }
    metrics = {
        "pre_valid_coverage": round(pre_cov, 4),
        "post_valid_coverage": round(post_cov, 4),
        "mean_ndvi_pre_field": _nanmean(pre_f.ndvi, observed),
        "mean_ndvi_post_field": _nanmean(post_f.ndvi, observed),
        "mean_ndmi_change_field": _nanmean(post_f.ndmi - pre_f.ndmi, observed),
        "days_between_scenes": days_between,
        "damage_zones": zone_stats,
        "burn": burn,
        "sar_flood": flood,
    }
    summary = (
        f"Candidate damage on {affected / 10_000:.2f} ha ({fraction:.0%} of the field; plausible range "
        f"{low / 10_000:.2f}–{high / 10_000:.2f} ha) based on NDVI change between "
        f"{pre_ref.acquired_at:%Y-%m-%d} and {post_ref.acquired_at:%Y-%m-%d}. Severity band: {severity}. "
        + (
            f"Burn index: {burn['burnt_area_m2'] / 10_000:.2f} ha burnt "
            f"({burn['burnt_standing_crop_m2'] / 10_000:.2f} ha standing crop, "
            f"{burn['burnt_residue_m2'] / 10_000:.2f} ha residue). "
            if burn["status"] == "ok" and burn["burnt_area_m2"] > 0
            else ""
        )
        + (
            f"Sentinel-1 shows {flood['flooded_area_m2'] / 10_000:.2f} ha of flood water "
            f"({flood['flooded_standing_crop_m2'] / 10_000:.2f} ha on standing crop). "
            if flood["status"] == "ok" and flood["flooded_area_m2"] > 0
            else ""
        )
        + "Decision-support evidence only; a human reviewer makes the claim decision."
    )
    return AssessmentComputation(
        pre=SceneSummary(
            pre_ref, round(pre_cov * 100, 2), _footprint(pre_scene), {"notes": pre_scene.notes}, pre_align
        ),
        post=SceneSummary(
            post_ref,
            round(post_cov * 100, 2),
            _footprint(post_scene),
            {"notes": post_scene.notes},
            post_align,
        ),
        field_area_m2=round(field_geodesic, 2),
        field_area_pixels_m2=round(field_px_area, 2),
        observed_area_m2=round(observed_area, 2),
        affected_area_m2=round(affected, 2),
        affected_low_m2=round(low, 2),
        affected_high_m2=round(high, 2),
        affected_fraction=round(fraction, 5),
        severity=severity,
        confidence=prediction.confidence,
        uncertainty=uncertainty,
        limitations=limitations,
        metrics=metrics,
        summary=summary,
        outputs=outputs,
        parameters={
            **prediction.parameters,
            "max_cloud_pct": max_cloud_pct,
            "min_valid_coverage": MIN_VALID_COVERAGE,
            "area_method": "pixel count x pixel area in projected UTM grid (metres); field area geodesic",
            "pipeline_version": PIPELINE_VERSION,
            **({"experimental_ai": experimental_ai} if experimental_ai is not None else {}),
            **({"rf_severity": rf_severity} if rf_severity is not None else {}),
        },
    )


def _nanmean(arr: np.ndarray, where: np.ndarray) -> float | None:
    vals = arr[where & np.isfinite(arr)]
    return round(float(vals.mean()), 4) if vals.size else None


def _footprint(scene) -> list[float]:
    h, w = scene.shape
    bounds = transform_bounds(scene.crs, "EPSG:4326", *array_bounds(h, w, scene.transform))
    return [round(v, 6) for v in bounds]


def _rf_severity(model, pre_scene, post_scene, observed, area_severity: str) -> dict[str, Any]:
    """Random Forest severity from change features over the observed field pixels (S2, plus S1 if present).

    Failures are logged and recorded, never fatal: the area-based severity remains the assessment's figure.
    """
    from ..ml.severity_rf import field_features, optical_layers, sar_layers

    info: dict[str, Any] = {
        "status": "ok",
        "model": f"{model.name}@{model.version}",
        "dataset_version": model.dataset_version,
        "approval_status": model.approval_status,
        "test_metrics": model.test_metrics,
        "notice": "Machine-learning severity estimate for decision support; the reviewer decides.",
    }
    try:
        optical = optical_layers(pre_scene.bands, post_scene.bands)
        sar = sar_valid = None
        if pre_scene.sar is not None and post_scene.sar is not None:
            sar = sar_layers(
                pre_scene.sar["VV"], pre_scene.sar["VH"], post_scene.sar["VV"], post_scene.sar["VH"]
            )
            sar_valid = np.ones(observed.shape, bool)
            for arr in (*pre_scene.sar.values(), *post_scene.sar.values()):
                sar_valid &= np.isfinite(arr) & (arr != 0)
        opt_vec, fusion_vec = field_features(optical, observed, sar, sar_valid)
        pred = model.predict(opt_vec, fusion_vec)
    except (ValueError, KeyError, IndexError, MemoryError, ModelUnavailable) as exc:  # never fatal
        log.warning("RF severity failed", extra={"error_type": type(exc).__name__})
        return {**info, "status": "failed", "error_type": type(exc).__name__}
    info.update(pred.as_dict())
    info["sensors"] = "Sentinel-2 + Sentinel-1 SAR" if pred.variant == "fusion" else "Sentinel-2 only"
    info["area_based_severity"] = area_severity
    info["agrees_with_area_band"] = pred.severity == area_severity
    return info


def _experimental_ai_layer(preview_model, pre_f, post_f, pre_bands, post_bands, observed, in_field, grid):
    """Run the unapproved comparison model. Its figures are kept apart from the assessment's own.

    Failures are recorded and logged but never fail the assessment.
    """
    info: dict[str, Any] = {
        "status": "ok",
        "model": f"{preview_model.name}@{preview_model.version}",
        "dataset_version": preview_model.dataset_version,
        "approval_status": preview_model.approval_status,
        "threshold": preview_model.threshold,
        "test_metrics": preview_model.test_metrics,
        "test_samples": preview_model.test_samples,
        "notice": "EXPERIMENTAL: not validated or approved; comparison only, not evidence.",
    }
    try:
        probs = preview_model.predict_proba(stack_inputs(pre_f, post_f, pre_bands, post_bands))
    except (RuntimeError, ValueError, MemoryError, ModelUnavailable) as exc:
        log.warning("experimental AI layer failed", extra={"error_type": type(exc).__name__})
        return {**info, "status": "failed", "error_type": type(exc).__name__}, []
    damaged = observed & (probs >= preview_model.threshold)
    pa = grid.pixel_area_m2
    field_px_area = float(in_field.sum()) * pa
    area = float(damaged.sum()) * pa
    info.update(
        affected_area_m2=round(area, 2),
        affected_fraction=round(min(1.0, area / field_px_area), 5) if field_px_area else None,
        mean_probability_observed=round(float(probs[observed].mean()), 4) if observed.any() else None,
    )
    mask = np.full(grid.shape, MASK_NODATA, dtype="uint8")
    mask[in_field] = 2
    mask[observed] = 0
    mask[damaged] = 1
    png, bounds = mask_preview(mask, grid, AI_PREVIEW_RGBA)
    desc = "EXPERIMENTAL AI damage (orange) - unvalidated, comparison only"
    return info, [
        OutputFile(
            "ai_preview_mask.tif",
            "mask",
            "image/tiff",
            geotiff_bytes(
                mask, grid, MASK_NODATA, "EXPERIMENTAL AI: 0=no damage,1=damage,2=unobserved,255=outside"
            ),
            desc,
        ),
        OutputFile("ai_preview_mask.png", "preview", "image/png", png, desc, bounds),
    ]
