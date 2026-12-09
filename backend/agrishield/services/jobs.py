"""PostgreSQL-backed job queue with idempotent submission, leases, retries and safe failure codes."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from flask import current_app, g
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from ..auth.principal import Principal
from ..errors import Conflict
from ..extensions import db
from ..models import InsuranceClaim, ProcessingJob
from .audit import record_audit

JOB_ELIGIBLE_CLAIM_STATUSES = {"submitted", "under_review", "returned"}
BACKOFF_BASE_SECONDS = 30
BACKOFF_MAX_SECONDS = 3600


def request_hash(params: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()


def submit_assessment_job(
    principal: Principal, claim: InsuranceClaim, params: dict[str, Any], idempotency_key: str
) -> tuple[ProcessingJob, bool]:
    """Return (job, created). Same key + same params => existing job; different params => 409."""
    params = {**params, "claim_id": str(claim.id), "field_id": str(claim.field_id)}
    digest = request_hash(params)
    existing = db.session.execute(
        select(ProcessingJob).where(
            ProcessingJob.org_id == claim.org_id, ProcessingJob.idempotency_key == idempotency_key
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_hash != digest:
            raise Conflict(
                "Idempotency-Key was already used with different parameters.", code="idempotency_key_reused"
            )
        return existing, False

    if claim.status not in JOB_ELIGIBLE_CLAIM_STATUSES:
        raise Conflict(
            f"Assessments can only be requested for submitted claims (claim is {claim.status}).",
            code="claim_not_eligible",
        )
    active = db.session.execute(
        select(ProcessingJob.id)
        .where(ProcessingJob.claim_id == claim.id, ProcessingJob.status.in_(("queued", "running")))
        .limit(1)
    ).scalar_one_or_none()
    if active is not None:
        raise Conflict(
            "An assessment job is already in progress for this claim.",
            code="job_in_progress",
            details={"job_id": str(active)},
        )

    settings = current_app.config["SETTINGS"]
    job = ProcessingJob(
        org_id=claim.org_id,
        claim_id=claim.id,
        field_id=claim.field_id,
        job_type="damage_assessment",
        status="queued",
        idempotency_key=idempotency_key,
        request_hash=digest,
        request_params=params,
        max_attempts=settings.job_max_attempts,
        requested_by=principal.profile_id,
        correlation_id=getattr(g, "request_id", None),
    )
    db.session.add(job)
    try:
        db.session.flush()
    except IntegrityError:
        # Concurrent submission with the same key won the race: return that job.
        db.session.rollback()
        winner = db.session.execute(
            select(ProcessingJob).where(
                ProcessingJob.org_id == claim.org_id, ProcessingJob.idempotency_key == idempotency_key
            )
        ).scalar_one()
        if winner.request_hash != digest:
            raise Conflict(
                "Idempotency-Key was already used with different parameters.", code="idempotency_key_reused"
            ) from None
        return winner, False
    record_audit(
        "job.requested", "processing_job", job.id, org_id=claim.org_id, metadata={"job_type": job.job_type}
    )
    return job, True


def cancel_job(job: ProcessingJob) -> ProcessingJob:
    locked = db.session.execute(
        select(ProcessingJob).where(ProcessingJob.id == job.id).with_for_update()
    ).scalar_one()
    if locked.status != "queued":
        raise Conflict(
            f"Only queued jobs can be cancelled (job is {locked.status}).", code="job_not_cancellable"
        )
    locked.status = "cancelled"
    locked.finished_at = datetime.now(UTC)
    record_audit("job.cancelled", "processing_job", locked.id, org_id=locked.org_id)
    return locked


CLAIM_NEXT_SQL = text(
    """
    UPDATE processing_jobs AS j
       SET status = 'running',
           attempts = j.attempts + 1,
           locked_by = :worker,
           lease_expires_at = now() + make_interval(secs => :lease),
           started_at = coalesce(j.started_at, now()),
           progress_stage = 'starting'
     WHERE j.id = (
           SELECT id FROM processing_jobs
            WHERE (status = 'queued' AND run_after <= now())
               OR (status = 'running' AND lease_expires_at < now())
            ORDER BY run_after, created_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1)
    RETURNING j.id, j.attempts, j.max_attempts
    """
)


def claim_next_job(worker_id: str, lease_seconds: int) -> uuid.UUID | None:
    """Atomically lease the next runnable job (queued, or running with an expired lease)."""
    row = db.session.execute(CLAIM_NEXT_SQL, {"worker": worker_id[:128], "lease": lease_seconds}).first()
    if row is None:
        db.session.commit()
        return None
    job_id, attempts, max_attempts = row
    if attempts > max_attempts:
        # A worker died repeatedly while holding this job: stop retrying.
        _finish_failed(job_id, "attempts_exhausted", "The job exceeded its retry limit.")
        db.session.commit()
        return None
    db.session.commit()
    return job_id


def backoff_seconds(attempts: int) -> int:
    return min(BACKOFF_BASE_SECONDS * (2 ** max(attempts - 1, 0)), BACKOFF_MAX_SECONDS)


def set_stage(job_id: uuid.UUID, stage: str, worker_id: str, lease_seconds: int) -> None:
    """Record progress and extend the lease; raises if this worker no longer owns the job."""
    result = db.session.execute(
        text(
            "UPDATE processing_jobs SET progress_stage = :stage, "
            "lease_expires_at = now() + make_interval(secs => :lease) "
            "WHERE id = :id AND status = 'running' AND locked_by = :worker"
        ),
        {"stage": stage[:64], "lease": lease_seconds, "id": job_id, "worker": worker_id},
    )
    db.session.commit()
    if result.rowcount != 1:
        raise LeaseLost()


class LeaseLost(Exception):
    """Another worker reclaimed the job (lease expired)."""


def _finish_failed(job_id: uuid.UUID, code: str, message: str) -> None:
    job = db.session.get(ProcessingJob, job_id)
    if job is None:
        raise RuntimeError("processing job disappeared")
    job.status = "failed"
    job.error_code = code[:64]
    job.error_message = message[:500]
    job.finished_at = datetime.now(UTC)
    job.locked_by = None
    job.lease_expires_at = None
    record_audit(
        "job.failed",
        "processing_job",
        job.id,
        org_id=job.org_id,
        actor_type="worker",
        correlation_id=job.correlation_id,
        metadata={"error_code": code, "attempts": job.attempts},
    )


def mark_failed(job_id: uuid.UUID, code: str, message: str) -> None:
    _finish_failed(job_id, code, message)
    db.session.commit()


def mark_retry_or_fail(job_id: uuid.UUID, code: str, message: str, extra_delay: int = 0) -> str:
    job = db.session.get(ProcessingJob, job_id)
    if job is None:
        raise RuntimeError("processing job disappeared")
    if job.attempts >= job.max_attempts:
        _finish_failed(job_id, code, message)
        db.session.commit()
        return "failed"
    job.status = "queued"
    job.error_code = code[:64]
    job.error_message = message[:500]
    job.run_after = datetime.now(UTC) + timedelta(seconds=backoff_seconds(job.attempts) + extra_delay)
    job.locked_by = None
    job.lease_expires_at = None
    job.progress_stage = "retry_scheduled"
    record_audit(
        "job.retry_scheduled",
        "processing_job",
        job.id,
        org_id=job.org_id,
        actor_type="worker",
        correlation_id=job.correlation_id,
        metadata={"error_code": code, "attempts": job.attempts},
    )
    db.session.commit()
    return "queued"


def mark_succeeded(job: ProcessingJob) -> None:
    job.status = "succeeded"
    job.error_code = None
    job.error_message = None
    job.finished_at = datetime.now(UTC)
    job.progress_stage = "completed"
    job.locked_by = None
    job.lease_expires_at = None
    record_audit(
        "job.succeeded",
        "processing_job",
        job.id,
        org_id=job.org_id,
        actor_type="worker",
        correlation_id=job.correlation_id,
        metadata={"attempts": job.attempts},
    )
