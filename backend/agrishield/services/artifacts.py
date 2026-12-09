"""Artifact lifecycle: store bytes privately, record metadata/provenance, issue short-lived links,
reconcile checksums, and apply retention."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from flask import current_app
from sqlalchemy import select

from ..extensions import db
from ..models import Artifact
from ..storage import StorageError, current_store, sha256_hex
from .audit import record_audit

log = logging.getLogger("agrishield.artifacts")


def claim_prefix(org_id: uuid.UUID, claim_id: uuid.UUID) -> str:
    return f"org/{org_id}/claims/{claim_id}"


def store_artifact(
    *,
    org_id: uuid.UUID,
    kind: str,
    key: str,
    data: bytes,
    media_type: str,
    claim_id: uuid.UUID | None = None,
    field_id: uuid.UUID | None = None,
    source_job_id: uuid.UUID | None = None,
    provenance: dict[str, Any] | None = None,
    original_filename: str | None = None,
    created_by: uuid.UUID | None = None,
) -> Artifact:
    """Upload bytes then add the metadata row to the current transaction (caller commits).

    If the DB transaction later fails, the object is orphaned; `flask retention sweep` reconciles.
    Keys are deterministic per job, so job retries overwrite rather than duplicate.
    """
    store = current_store()
    store.put(key, data, media_type)
    existing = db.session.execute(
        select(Artifact).where(Artifact.bucket == store.bucket, Artifact.object_key == key)
    ).scalar_one_or_none()
    digest = sha256_hex(data)
    if existing is not None:
        if existing.sha256 != digest:
            raise StorageError("artifact key already recorded with different content")
        return existing
    artifact = Artifact(
        org_id=org_id,
        kind=kind,
        bucket=store.bucket,
        object_key=key,
        sha256=digest,
        size_bytes=len(data),
        media_type=media_type,
        claim_id=claim_id,
        field_id=field_id,
        source_job_id=source_job_id,
        provenance=provenance or {},
        original_filename=original_filename,
        created_by=created_by,
    )
    db.session.add(artifact)
    db.session.flush()
    return artifact


def signed_url_for(artifact: Artifact, *, org_id: uuid.UUID, purpose: str) -> tuple[str, datetime]:
    if artifact.retention_state == "deleted":
        raise StorageError("artifact has been deleted")
    settings = current_app.config["SETTINGS"]
    ttl = settings.signed_url_ttl_seconds
    ext = {
        "application/pdf": "pdf",
        "image/png": "png",
        "image/tiff": "tif",
        "application/json": "json",
        "application/geo+json": "geojson",
        "image/jpeg": "jpg",
        "application/zip": "zip",
    }.get(artifact.media_type, "bin")
    filename = f"{artifact.kind}-{str(artifact.id)[:8]}.{ext}"
    url = current_store().signed_download_url(artifact.object_key, ttl, filename, artifact.media_type)
    # Audit the issuance, never the URL itself.
    record_audit(
        f"{purpose}.download_link_issued",
        "artifact",
        artifact.id,
        org_id=org_id,
        metadata={"ttl_seconds": ttl, "kind": artifact.kind},
    )
    return url, datetime.now(UTC) + timedelta(seconds=ttl)


def verify_artifact(artifact: Artifact) -> bool:
    """Recompute the checksum of stored bytes and compare with the recorded value."""
    try:
        data = current_store().get(artifact.object_key)
    except StorageError:
        return False
    return len(data) == artifact.size_bytes and sha256_hex(data) == artifact.sha256
