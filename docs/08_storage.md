# 08 — Storage and Artifacts

Binaries (GeoTIFFs, previews, PDFs, uploads) live in **private object storage**. PostgreSQL stores only metadata: object key, SHA-256, size, media type, kind, source job, provenance and retention state. Public URLs are never stored.

## Backends (`agrishield/storage`)

| Backend | Use | Notes |
|---|---|---|
| `local` | development/test only (config refuses it in staging/production) | Files under `STORAGE_LOCAL_ROOT`; downloads via HMAC-signed, expiring tokens at `/api/v1/storage/local/<token>` |
| `supabase` | staging/production | Private bucket `STORAGE_BUCKET`, accessed server-side with `SUPABASE_SERVICE_ROLE_KEY` (secret manager only, never in React). Signed URLs from `/object/sign`. **Not exercised against a real Supabase project**: unit-tested with mocked HTTP only. |

Bucket setup (client, in their project): create a **private** bucket `agrishield-private`. Do not add storage policies for `anon` or `authenticated`; only the server uses it. Set the bucket's file-size limit to at least `UPLOAD_MAX_BYTES`.

## Object keys

The layout is `org/{org_id}/claims/{claim_id}/{category}/{uuid}-{safe_name}`. Keys are generated server-side, validated against traversal and odd characters (`check_key`), and constrained in the database.

## Upload validation (`services/uploads.py`)

- The size limit is `UPLOAD_MAX_BYTES` (default 50 MiB).
- The file signature is sniffed. The declared MIME type and extension must agree with the sniffed type.
- **GeoTIFF:** opened with rasterio. Requires a CRS and a geotransform; at most 20 000 px per side and 32 bands.
- **PNG/JPEG:** dimensions at most 10 000 px.
- **PDF:** must end with `%%EOF`. Rejected if it contains `/JavaScript`, `/JS`, `/Launch`, `/EmbeddedFile` or `/OpenAction`. This is a byte-marker heuristic, not a full PDF parser.
- **GeoJSON:** at most 5 MiB and valid JSON geometry.
- **ZIP (shapefile):** at most 50 entries and 200 MiB uncompressed; compression ratio at most 100; no absolute or `..` paths; no encrypted entries; shapefile-component extensions only.
- The filename is sanitized.
- `malware_scan: "not_configured"` is recorded honestly. A scanner is a client decision.

## Downloads

- `POST /api/v1/artifacts/{id}/download-url` (analyst/reviewer in the org) and `POST /api/v1/reports/{id}/download-url` (analyst/reviewer/admin) return a URL valid for `SIGNED_URL_TTL_SECONDS` (default 300 s; 30–900 allowed).
- Each issuance is audited. The URL itself is never logged or audited.
- Expired and tampered tokens return 403.

## Retention (`services/retention.py`, `flask retention sweep|reconcile`)

States are `active → pending_deletion → deleted`, plus `retention_hold` (legal hold).
- `sweep` deletes due objects and keeps the metadata row as a tombstone (`deleted_at`). Downloads then return 409 `artifact_deleted`.
- Report and assessment evidence, and any artifact of a decided (approved or rejected) claim, cannot be scheduled for deletion unless `allow_evidence=True`. That is an explicit, audited operator choice.
- A retention hold blocks deletion.
- `reconcile` re-hashes stored objects and reports missing or mismatched ones.

The retention periods themselves are a client/legal decision (decision 4). No automatic schedule is configured.

## Tests

- `test_unit_uploads_storage.py`: signatures, limits, zip bombs, PDF scripts, keys, signing and expiry, and the Supabase client with mocked HTTP.
- `test_api_jobs_storage_contract.py`: farmers denied upload and download; rejected uploads; expired and tampered links; checksum reconcile; retention tombstones; evidence protected from deletion.
- `test_api_rollback.py`: a storage outage leaves no metadata row.
