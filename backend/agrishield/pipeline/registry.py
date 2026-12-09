"""Select imagery providers and damage models from configuration."""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from ..config import Settings
from .inference.base import DamageModel, ModelUnavailable
from .inference.baseline import SpectralChangeBaseline
from .providers.base import ImageryProvider, ProviderPermanentError
from .providers.fixture import FixtureImageryProvider


def get_provider(settings: Settings, fixture_scenario: str | None) -> ImageryProvider:
    if settings.imagery_provider == "fixture":
        if settings.app_env in {"production", "demo"}:
            raise ProviderPermanentError(
                "synthetic provider is disabled in production and demo", code="provider_not_configured"
            )
        return FixtureImageryProvider(fixture_scenario or "damage")
    if settings.imagery_provider == "earthengine":
        from .providers.earthengine import EarthEngineImageryProvider

        return EarthEngineImageryProvider(_ee_client(settings.gee_project, settings.gee_service_account_key))
    raise ProviderPermanentError("imagery provider is not configured", code="provider_not_configured")


@lru_cache(maxsize=1)
def _ee_client(project: str, key_file: str | None):
    from .providers.earthengine import LiveEarthEngineClient

    return LiveEarthEngineClient(project, key_file)


def get_model(settings: Settings) -> DamageModel:
    if settings.damage_model == "spectral-baseline":
        return SpectralChangeBaseline()
    if settings.damage_model == "unet-resnet50":
        checkpoint = os.environ.get("MODEL_CHECKPOINT_PATH")
        evaluation = os.environ.get("MODEL_EVALUATION_REPORT")
        if not checkpoint or not evaluation:
            # Refuse to run an unevaluated model as evidence.
            raise ModelUnavailable("U-Net model requires a checkpoint and an approved evaluation report")
        from ..ml.unet import UNetDamageModel  # optional torch dependency

        return UNetDamageModel.load(checkpoint, evaluation)
    raise ModelUnavailable("unknown damage model")


log = logging.getLogger(__name__)


def get_preview_model(settings: Settings):
    """The optional EXPERIMENTAL comparison model (development and demo only), or None.

    A preview model that fails to load is logged and skipped: it must never block the assessment.
    """
    source = settings.ml_preview_checkpoint or settings.ml_preview_remote_url
    if not (source and settings.ml_preview_report) or not settings.allows_experimental_models:
        return None
    try:
        if settings.ml_preview_remote_url:
            return _load_remote_preview(settings.ml_preview_remote_url, settings.ml_preview_report)
        return _load_preview(settings.ml_preview_checkpoint, settings.ml_preview_report)
    except (ImportError, OSError, ValueError, KeyError, RuntimeError, ModelUnavailable) as exc:
        log.warning("ML preview model unavailable", extra={"error_type": type(exc).__name__})
        return None


@lru_cache(maxsize=1)
def _load_remote_preview(space_url: str, report: str):
    from ..ml.remote_preview import RemoteUNetPreviewModel  # no torch needed

    return RemoteUNetPreviewModel(space_url, report)


@lru_cache(maxsize=1)
def _load_preview(checkpoint: str, report: str):
    from ..ml.unet import UNetPreviewModel  # optional torch dependency

    return UNetPreviewModel.load(checkpoint, report)


def get_severity_model(settings: Settings):
    """The Random Forest severity classifier, or None when not configured or not loadable.

    Outside development and demo an unapproved model is not used: its output must not reach real claims until the
    client's reviewer approves its evaluation report. A model that fails to load never blocks assessments.
    """
    if not (settings.rf_severity_model and settings.rf_severity_report):
        return None
    try:
        model = _load_severity(settings.rf_severity_model, settings.rf_severity_report)
    # I/O, checksum/version mismatch or a corrupt bundle must never block an assessment.
    except (ImportError, OSError, ValueError, KeyError, AttributeError, EOFError, ModelUnavailable) as exc:
        log.warning("RF severity model unavailable", extra={"error_type": type(exc).__name__})
        return None
    if model.approval_status != "approved" and not (
        settings.allows_experimental_models or settings.app_env == "test"
    ):
        log.warning("RF severity model is not approved; disabled outside development")
        return None
    return model


@lru_cache(maxsize=1)
def _load_severity(bundle: str, report: str):
    from ..ml.severity_rf import RandomForestSeverityModel

    return RandomForestSeverityModel.load(bundle, report)
