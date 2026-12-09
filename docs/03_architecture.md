# 03 — Architecture and Service Boundaries

```text
                       HTTPS + Bearer JWT (+ X-Org-Id, X-Request-ID)
 React/Vite SPA ───────────────────────────────────────────────> Flask API (agrishield)
   │  (Supabase Auth sign-in only;                                   │  validates JWT (iss/aud/sig/exp/sub)
   │   publishable/anon key, never service keys)                     │  loads roles from PostgreSQL
   │                                                                 │  authorizes every object
   │<──── short-lived signed URLs (artifacts, reports) ──────────────┤  writes audit events
   │                                                                 │
   │                                       SQLAlchemy/psycopg (TLS)  ▼
   │                              ┌─────────── Supabase PostgreSQL (authoritative) ───────────┐
   │                              │ app tables · RLS · audit_logs (append-only) ·            │
   │                              │ processing_jobs (queue: FOR UPDATE SKIP LOCKED)          │
   │                              └───────────────────────────────▲──────────────────────────┘
   │                                                              │ claim/lease jobs, write results
   │                                                    Worker process(es) (`flask worker run`)
   │                                                              │
   │                                 ┌────────────────────────────┼────────────────────────────┐
   │                                 ▼                            ▼                            ▼
   └──────────────────────> Private object storage    Imagery provider interface     Damage model interface
        (signed GET only)   (Supabase Storage / local   (fixture | Earth Engine/STAC   (spectral baseline |
                             dev store): GeoTIFF, PNG,   when approved)                  U-Net/ResNet-50 when
                             masks, PDFs                                                 evaluated checkpoint)
```

## Components and ownership

| Component | Code | Owns | Never does |
|---|---|---|---|
| React SPA | `frontend/` | UI state, client-side validation for usability | hold DB credentials/service keys; make authorization decisions |
| Flask API | `backend/agrishield/api`, `auth`, `services` | authentication verification, authorization, business rules, claim state machine, audit, signed URL issuance | run long raster/model work inside a request |
| Worker | `backend/agrishield/worker.py`, `pipeline/` | imagery acquisition, preprocessing, inference, artifact writing | decide claims; trust provider data without validation |
| PostgreSQL (Supabase) | `backend/migrations/` | all relational records, job queue, audit log, RLS for Data API | store raster/PDF bytes |
| Object storage | `backend/agrishield/storage/` | bytes of rasters, masks, previews, reports | expose public URLs |

There is exactly one source of truth for records: Supabase PostgreSQL. The job queue lives in the same database (no Redis/broker), which keeps job state transactional with assessment results and avoids a second stateful system. If throughput outgrows it, a broker can be added behind `services/jobs.py` without changing the API.

## Request / auth flow
1. User signs in with Supabase Auth (or, in local development only, the dev login that issues locally-signed tokens through the same verification path).
2. SPA calls Flask with `Authorization: Bearer <access token>`, optional `X-Org-Id`, and `X-Request-ID`.
3. Flask verifies signature (JWKS for RS256/ES256, or legacy HS256 secret), `iss`, `aud`, `exp`, `iat`, UUID `sub`. Token role/app_metadata claims are ignored.
4. Flask loads `profiles` + active `profile_roles` for `sub`; unknown subjects are provisioned as `pending` with no roles; `disabled` → 403.
5. Route policy checks role in the resolved org; object loaders filter by org and ownership (cross-org → 404).
6. Writes and their audit events commit in the same transaction.

## Job lifecycle
```text
POST /claims/{id}/assessment-jobs (Idempotency-Key) → 202 {job_id, status: queued}
queued ──worker claims (SKIP LOCKED, lease)──> running ──success──> succeeded
   │                                             │ transient error, attempts < max → queued (run_after = backoff)
   │                                             │ permanent error / attempts exhausted → failed (safe error_code)
   │                                             └ lease expired (worker died) → reclaimed by another worker
   └──cancel──> cancelled
```
- Idempotency: `(org_id, idempotency_key)` unique; replays return the existing job; mismatched params → 409.
- Results are idempotent per job: `damage_assessments.job_id` is unique; object keys are deterministic per job so retries overwrite rather than duplicate.
- Orphaned objects (stored but DB commit failed) are reconciled by the retention sweep (`flask retention sweep`).

## Correlation IDs
`X-Request-ID` (validated `[A-Za-z0-9-]{8,64}`, else generated) is attached to logs, audit events, error envelopes, and copied to jobs so worker logs share the originating id.

## Provider integrations
`pipeline/providers/base.py` defines `ImageryProvider.search()` / `.fetch()` with typed errors: `ProviderTransientError` (retry), `ProviderQuotaError` (retry with longer backoff), `ProviderPermanentError`, `NoImageryError`. Only `fixture` is implemented; real providers require client approval of source, terms, quotas and credentials (`docs/02` open decisions).

## Trust boundaries
1. Browser ↔ API: untrusted input; JSON schema validation (pydantic), size limits, rate limits, CORS allowlist.
2. API ↔ DB: server role `agrishield_api` (least privilege, no DDL/DELETE, audit insert-only). See `docs/07`.
3. API/worker ↔ storage: service credential server-side only; downloads via ≤ 5-minute signed URLs.
4. Worker ↔ providers/models: provider data and model output validated and treated as untrusted evidence.

## Deployment topology
Client decision. Reference shape: static SPA hosting + Flask (gunicorn) container + ≥1 worker container + Supabase project per environment (dev/staging/prod). See `docs/18_deployment_and_handoff.md`.
