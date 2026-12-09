"""Artifact retention: holds, scheduled deletion, sweeping, and orphan reconciliation.

Retention periods are a client decision (docs/02 open decision 4). Defaults here are conservative:
nothing is deleted unless explicitly scheduled; report PDFs/manifests and artifacts of decided claims
require ``allow_evidence=True`` (an explicit, audited operator decision).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from ..extensions import db
from ..models import Artifact, InsuranceClaim
from ..storage import StorageError, current_store
from .audit import record_audit

EVIDENCE_KINDS = {"report_pdf", "report_manifest"}


class RetentionError(Exception):
    pass


def place_hold(artifact: Artifact, actor_id: uuid.UUID | None = None) -> None:
    if artifact.retention_state == "deleted":
        raise RetentionError("artifact already deleted")
    artifact.retention_state = "retention_hold"
    artifact.retain_until = None
    record_audit(
        "artifact.retention_hold",
        "artifact",
        artifact.id,
        org_id=artifact.org_id,
        actor_id=actor_id,
        actor_type="user" if actor_id else "system",
        metadata={"retention_state": "retention_hold"},
    )


def schedule_deletion(
    artifact: Artifact, after_days: int, *, allow_evidence: bool = False, actor_id: uuid.UUID | None = None
) -> None:
    if artifact.retention_state in {"retention_hold", "deleted"}:
        raise RetentionError(f"artifact is {artifact.retention_state}")
    if not allow_evidence:
        if artifact.kind in EVIDENCE_KINDS:
            raise RetentionError("report evidence requires allow_evidence=True")
        if artifact.claim_id is not None:
            claim = db.session.get(InsuranceClaim, artifact.claim_id)
            if claim is not None and claim.status in {"approved", "rejected"}:
                raise RetentionError("artifacts of decided claims require allow_evidence=True")
    artifact.retention_state = "pending_deletion"
    artifact.retain_until = datetime.now(UTC) + timedelta(days=max(after_days, 0))
    record_audit(
        "artifact.deletion_scheduled",
        "artifact",
        artifact.id,
        org_id=artifact.org_id,
        actor_id=actor_id,
        actor_type="user" if actor_id else "system",
        metadata={"retention_state": "pending_deletion"},
    )


def sweep(now: datetime | None = None, dry_run: bool = False) -> dict[str, int]:
    """Delete objects whose scheduled retention has elapsed; keep the metadata row as a tombstone."""
    now = now or datetime.now(UTC)
    due = (
        db.session.execute(
            select(Artifact)
            .where(Artifact.retention_state == "pending_deletion", Artifact.retain_until <= now)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    stats = {"due": len(due), "deleted": 0, "errors": 0}
    if dry_run:
        db.session.rollback()
        return stats
    store = current_store()
    for art in due:
        try:
            store.delete(art.object_key)
        except StorageError:
            stats["errors"] += 1
            continue
        art.retention_state = "deleted"
        art.deleted_at = now
        record_audit(
            "artifact.deleted",
            "artifact",
            art.id,
            org_id=art.org_id,
            actor_type="system",
            metadata={"kind": art.kind, "retention_state": "deleted"},
        )
        stats["deleted"] += 1
    db.session.commit()
    return stats


def reconcile(sample_limit: int = 1000) -> dict[str, int]:
    """Check that recorded, non-deleted artifacts still exist in storage (missing => alert)."""
    store = current_store()
    rows = (
        db.session.execute(
            select(Artifact)
            .where(Artifact.retention_state != "deleted")
            .order_by(Artifact.created_at.desc())
            .limit(sample_limit)
        )
        .scalars()
        .all()
    )
    missing = sum(1 for a in rows if not store.exists(a.object_key))
    return {"checked": len(rows), "missing": missing}
