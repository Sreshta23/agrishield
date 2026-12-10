"""Background worker: leases jobs from PostgreSQL and runs the assessment pipeline.

Run with ``flask --app agrishield worker run``. Multiple workers may run concurrently; leasing uses
``FOR UPDATE SKIP LOCKED`` so a job is processed by one worker at a time.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import socket
import threading
import uuid
from datetime import date
from typing import Any

from flask import current_app
from sqlalchemy import func, select
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError

from .extensions import db
from .models import (
    AgriculturalField,
    DamageAssessment,
    DisasterEvent,
    InsuranceClaim,
    ProcessingJob,
    SatelliteAcquisition,
)
from .pipeline.assessment import AssessmentComputation, SceneSummary, compute_assessment
from .pipeline.inference.base import ModelUnavailable
from .pipeline.providers.base import ProviderError, ProviderQuotaError
from .pipeline.registry import get_model, get_preview_model, get_provider, get_severity_model
from .services import jobs as jobsvc
from .services.artifacts import claim_prefix, store_artifact
from .services.audit import record_audit
from .services.verification import AssessmentFacts, verify_claim
from .storage import StorageError

log = logging.getLogger("agrishield.worker")


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


def run_once(wid: str) -> uuid.UUID | None:
    settings = current_app.config["SETTINGS"]
    job_id = jobsvc.claim_next_job(wid, settings.job_lease_seconds)
    if job_id is None:
        return None
    job = db.session.get(ProcessingJob, job_id)
    if job is None:
        raise RuntimeError("processing job disappeared")
    log.info(
        "job started",
        extra={"job_id": str(job_id), "attempt": job.attempts, "correlation_id": job.correlation_id},
    )
    try:
        if job.job_type == "damage_assessment":
            run_assessment_job(job_id, wid)
        else:
            jobsvc.mark_failed(job_id, "unsupported_job_type", "Unsupported job type.")
    except jobsvc.LeaseLost:
        db.session.rollback()
        log.warning("lease lost; another worker owns the job", extra={"job_id": str(job_id)})
    except ProviderError as exc:
        db.session.rollback()
        if exc.transient:
            delay = 300 if isinstance(exc, ProviderQuotaError) else 0
            outcome = jobsvc.mark_retry_or_fail(job_id, exc.code, _safe_message(exc), extra_delay=delay)
            log.warning(
                "transient provider error",
                extra={"job_id": str(job_id), "error_code": exc.code, "outcome": outcome},
            )
        else:
            jobsvc.mark_failed(job_id, exc.code, _safe_message(exc))
            log.info("job failed", extra={"job_id": str(job_id), "error_code": exc.code})
    except StorageError as exc:
        db.session.rollback()
        if exc.transient:
            jobsvc.mark_retry_or_fail(job_id, "storage_unavailable", "Object storage was unavailable.")
        else:
            jobsvc.mark_failed(job_id, "storage_error", "Object storage rejected an operation.")
    except ModelUnavailable:
        db.session.rollback()
        jobsvc.mark_failed(job_id, "model_unavailable", "The configured damage model is not available.")
    except Exception:
        db.session.rollback()
        log.exception("job crashed", extra={"job_id": str(job_id)})
        jobsvc.mark_retry_or_fail(job_id, "internal_error", "Unexpected processing error.")
    return job_id


def _discard_session() -> None:
    # The connection is usually already gone, so the rollback itself may fail; the session is dropped either way.
    with contextlib.suppress(SQLAlchemyError):
        db.session.rollback()
    db.session.remove()


def _safe_message(exc: Exception) -> str:
    # Provider messages are produced by our own code paths; still bound length and strip newlines.
    return " ".join(str(exc).split())[:300]


def run_forever(stop_after: int | None = None, stop_event: threading.Event | None = None) -> None:
    """Poll for jobs until stopped. SIGTERM/SIGINT finish the current job, then exit (graceful deploys)."""
    settings = current_app.config["SETTINGS"]
    stop = stop_event or threading.Event()
    if stop_event is None and threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
    wid = worker_id()
    log.info("worker started", extra={"worker": wid})
    processed = 0
    db_failures = 0
    while not stop.is_set() and (stop_after is None or processed < stop_after):
        try:
            job_id = run_once(wid)
        except (OperationalError, InterfaceError) as exc:
            # The database or its pooler dropped us (restart, network blip, pool full). Do not exit: back off
            # and try again. A job that was running keeps its lease; once the lease expires it is picked up again.
            db_failures += 1
            delay = min(60, 2 ** min(db_failures, 6))
            log.warning(
                "database unavailable; worker will retry",
                extra={
                    "worker": wid,
                    "attempt": db_failures,
                    "retry_in_s": delay,
                    "error_type": type(exc.orig).__name__,
                },
            )
            _discard_session()
            stop.wait(delay)
            continue
        db_failures = 0
        db.session.remove()
        if job_id is None:
            stop.wait(settings.worker_poll_seconds)
        else:
            processed += 1
    log.info("worker stopped", extra={"worker": wid, "processed": processed})


def run_assessment_job(job_id: uuid.UUID, wid: str) -> None:
    settings = current_app.config["SETTINGS"]
    job = db.session.get(ProcessingJob, job_id)
    if job is None or job.claim_id is None:
        raise RuntimeError("assessment job has no claim")

    existing = db.session.execute(
        select(DamageAssessment).where(DamageAssessment.job_id == job.id)
    ).scalar_one_or_none()
    if existing is not None:  # result committed by an earlier attempt that then lost its lease
        jobsvc.mark_succeeded(job)
        db.session.commit()
        return

    field = db.session.get(AgriculturalField, job.field_id)
    if field is None:
        raise RuntimeError("field for assessment job not found")
    params: dict[str, Any] = job.request_params
    # Read everything the download needs before set_stage() commits: touching an expired ORM attribute afterwards
    # would open a transaction that stays idle for the whole Earth Engine download, and the app role's 60 s
    # idle_in_transaction_session_timeout then kills the connection (docs/07).
    boundary = field.boundary_geojson
    jobsvc.set_stage(job.id, "acquiring_imagery", wid, settings.job_lease_seconds)

    provider = get_provider(settings, params.get("fixture_scenario"))
    model = get_model(settings)
    result = compute_assessment(
        boundary=boundary,
        pre_window=(
            date.fromisoformat(params["pre_window"]["start"]),
            date.fromisoformat(params["pre_window"]["end"]),
        ),
        post_window=(
            date.fromisoformat(params["post_window"]["start"]),
            date.fromisoformat(params["post_window"]["end"]),
        ),
        max_cloud_pct=float(params["max_cloud_pct"]),
        provider=provider,
        model=model,
        preview_model=get_preview_model(settings),
        severity_model=get_severity_model(settings),
    )
    jobsvc.set_stage(job.id, "storing_outputs", wid, settings.job_lease_seconds)
    persist_assessment(
        job,
        field,
        result,
        provider_name=provider.name,
        synthetic=provider.synthetic,
        provider_terms=provider.terms,
        model=model,
        code_version=settings.code_version,
    )
    db.session.commit()
    log.info("job succeeded", extra={"job_id": str(job.id)})


def persist_assessment(
    job: ProcessingJob,
    field: AgriculturalField,
    result: AssessmentComputation,
    *,
    provider_name: str,
    synthetic: bool,
    provider_terms: str,
    model,
    code_version: str,
) -> DamageAssessment:
    job = db.session.get(ProcessingJob, job.id)  # re-attach after set_stage commits
    claim = db.session.execute(
        select(InsuranceClaim).where(InsuranceClaim.id == job.claim_id).with_for_update(key_share=True)
    ).scalar_one()
    prefix = f"{claim_prefix(job.org_id, claim.id)}/jobs/{job.id}"
    common_prov = {
        "job_id": str(job.id),
        "provider": provider_name,
        "synthetic": synthetic,
        "pipeline": result.parameters.get("pipeline_version"),
        "code_version": code_version,
        "model": f"{model.name}@{model.version}",
    }
    artifacts = {}
    for out in result.outputs:
        art = store_artifact(
            org_id=job.org_id,
            kind=out.kind,
            key=f"{prefix}/{out.name}",
            data=out.data,
            media_type=out.media_type,
            claim_id=claim.id,
            field_id=field.id,
            source_job_id=job.id,
            provenance={
                **common_prov,
                "name": out.name,
                "description": out.description,
                **({"bounds_wgs84": out.bounds} if out.bounds else {}),
            },
        )
        artifacts[out.name] = art

    def acquisition(role: str, s: SceneSummary) -> SatelliteAcquisition:
        acq = SatelliteAcquisition(
            org_id=job.org_id,
            field_id=field.id,
            job_id=job.id,
            role=role,
            provider=s.ref.provider,
            platform=s.ref.platform,
            source_id=s.ref.source_id,
            acquired_at=s.ref.acquired_at,
            processing_baseline=s.ref.processing_baseline,
            cloud_cover_pct=s.ref.cloud_cover_pct,
            valid_coverage_pct=s.valid_coverage_pct,
            footprint_bbox=s.footprint_bbox,
            quality_flags=s.quality_flags,
            provenance={
                "provider": provider_name,
                "synthetic": synthetic,
                "terms": provider_terms,
                "scene_metadata": s.ref.metadata,
                "alignment": s.alignment,
                "search_window": job.request_params[f"{role}_window"],
            },
        )
        db.session.add(acq)
        return acq

    pre_acq, post_acq = acquisition("pre", result.pre), acquisition("post", result.post)
    db.session.flush()
    version = (
        db.session.scalar(
            select(func.max(DamageAssessment.version)).where(DamageAssessment.claim_id == claim.id)
        )
        or 0
    ) + 1
    rf = result.parameters.get("rf_severity") or {}
    burn = result.metrics.get("burn") or {}
    flood = result.metrics.get("sar_flood") or {}
    event = db.session.get(DisasterEvent, claim.event_id)
    verification = verify_claim(
        float(claim.claimed_affected_area_m2) if claim.claimed_affected_area_m2 is not None else None,
        claim.claimed_severity,
        claim.loss_date,
        AssessmentFacts(
            field_area_m2=result.field_area_m2,
            affected_area_m2=result.affected_area_m2,
            affected_low_m2=result.affected_low_m2,
            affected_high_m2=result.affected_high_m2,
            severity=result.severity,
            observed_fraction=float(result.uncertainty.get("observed_fraction", 1.0)),
            pre_acquired=result.pre.ref.acquired_at.date(),
            post_acquired=result.post.ref.acquired_at.date(),
            synthetic=synthetic,
            rf_severity=rf.get("severity") if rf.get("status") == "ok" else None,
            burnt_standing_crop_m2=burn.get("burnt_standing_crop_m2"),
            burnt_residue_m2=burn.get("burnt_residue_m2"),
            event_type=event.event_type if event else None,
            flooded_standing_crop_m2=flood.get("flooded_standing_crop_m2"),
            flooded_other_m2=flood.get("flooded_other_m2"),
        ),
    )
    assessment = DamageAssessment(
        org_id=job.org_id,
        claim_id=claim.id,
        field_id=field.id,
        job_id=job.id,
        version=version,
        method=model.method,
        model_name=model.name,
        model_version=model.version,
        dataset_version=model.dataset_version,
        code_version=code_version,
        pre_acquisition_id=pre_acq.id,
        post_acquisition_id=post_acq.id,
        field_area_m2=result.field_area_m2,
        observed_area_m2=result.observed_area_m2,
        affected_area_m2=result.affected_area_m2,
        affected_area_low_m2=result.affected_low_m2,
        affected_area_high_m2=result.affected_high_m2,
        affected_fraction=result.affected_fraction,
        severity=result.severity,
        confidence=result.confidence,
        uncertainty=result.uncertainty,
        limitations=result.limitations,
        metrics={
            **result.metrics,
            "parameters": result.parameters,
            "field_area_pixels_m2": result.field_area_pixels_m2,
            "claim_verification": verification,
            "artifacts": {name: {"id": str(a.id), "sha256": a.sha256} for name, a in artifacts.items()},
        },
        summary=result.summary,
        synthetic_data=synthetic,
    )
    db.session.add(assessment)
    db.session.flush()
    jobsvc.mark_succeeded(job)
    record_audit(
        "assessment.created",
        "damage_assessment",
        assessment.id,
        org_id=job.org_id,
        actor_type="worker",
        correlation_id=job.correlation_id,
        metadata={"version": version, "model_version": f"{model.name}@{model.version}"},
    )
    return assessment
