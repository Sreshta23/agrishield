"""Append-only audit events, written in the same transaction as the change they describe."""

from __future__ import annotations

import uuid
from typing import Any

from flask import g, has_app_context, has_request_context

from ..extensions import db
from ..models import AuditLog
from ..observability import redact

# Metadata keys that may be recorded. Anything else is dropped to keep PII and secrets out.
ALLOWED_METADATA_KEYS = {
    "from_status",
    "to_status",
    "transition",
    "role",
    "status",
    "job_type",
    "job_status",
    "attempts",
    "error_code",
    "kind",
    "size_bytes",
    "media_type",
    "sha256",
    "version",
    "assessment_version",
    "review_action",
    "report_version",
    "category",
    "severity",
    "fields_changed",
    "idempotent_replay",
    "ttl_seconds",
    "retention_state",
    "reason_provided",
    "count",
    "verified",
    "event_type",
    "model_version",
}


def _sanitize(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not metadata:
        return {}
    kept = {k: v for k, v in metadata.items() if k in ALLOWED_METADATA_KEYS}
    return redact(kept)


def record_audit(
    action: str,
    target_type: str,
    target_id: uuid.UUID | str | None,
    *,
    org_id: uuid.UUID | None,
    actor_id: uuid.UUID | None = None,
    actor_type: str = "user",
    outcome: str = "success",
    metadata: dict[str, Any] | None = None,
    correlation_id: str | None = None,
) -> None:
    if actor_id is None and actor_type == "user" and has_app_context() and has_request_context():
        principal = getattr(g, "principal", None)
        actor_id = principal.profile_id if principal else None
    if correlation_id is None and has_request_context():
        correlation_id = getattr(g, "request_id", None)
    db.session.add(
        AuditLog(
            org_id=org_id,
            actor_id=actor_id,
            actor_type=actor_type,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            outcome=outcome,
            correlation_id=correlation_id,
            metadata_=_sanitize(metadata),
        )
    )
