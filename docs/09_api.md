# 09 — API Contracts

The machine-readable contract is **`docs/openapi.json`** (OpenAPI 3.1, generated from the code with `flask --app agrishield openapi export ../docs/openapi.json`; the same document is served at `GET /api/v1/openapi.json`). A test fails if the committed file drifts from the implementation, or if any route is undocumented. It covers 37 paths, 49 operations and 60 schemas.

## Conventions

- **Versioning:** everything is under `/api/v1`. Breaking changes require `/api/v2`.
- **Auth:** `Authorization: Bearer <access token>`. Optional `X-Org-Id` selects the organisation when the user has several.
- **Validation:** pydantic models with `extra="forbid"`, so unknown fields, including privilege fields such as `status` or `role`, are rejected with 422. Validation errors list field locations and messages, never the submitted values.
- **Pagination:** `page` (≥ 1), `page_size` (1–100, default 25). The response is `{items, page, page_size, total}`. Filters are query parameters (e.g. `status`, `claim_id`, `farmer_id`).
- **Concurrency:** claim updates and transitions require `expected_version`. A stale version returns 409 `version_conflict`.
- **Idempotency:** `Idempotency-Key` (8–128 safe characters) is **required** for `POST /claims/{id}/assessment-jobs` and **optional** for `POST /claims/{id}/transitions`.
  - A replay of the same request returns the original result (`200`; transitions add `Idempotent-Replay: true`).
  - The same key with a different body returns 409 `idempotency_key_reused`.
- **Correlation:** send `X-Request-ID` (it is echoed back) or let the server generate one. Every error body carries `request_id`.
- **Rate limits:** default `300/minute` per client IP. Stricter limits apply to:
  - dev login, uploads and report generation: 20/minute;
  - assessment jobs: 10/minute;
  - signed download URLs: 60/minute.

  Exceeding a limit returns 429 `rate_limited`. For multiple instances, configure `RATELIMIT_STORAGE_URI` with a shared store such as Redis; the in-memory store is per process.

## Error envelope

```json
{"error": {"code": "version_conflict", "message": "The claim was changed by someone else.", "request_id": "…", "details": []}}
```

| Status | Meaning |
|---|---|
| 400 | malformed JSON / missing required header |
| 401 | missing or invalid token |
| 403 | role, membership, account state or conflict of interest |
| 404 | not found **or in another organisation** |
| 409 | state conflict |
| 422 | validation, invalid geometry, upload rejected, constraint violation |
| 429 | rate limited |
| 503 | database or storage unavailable (retry) |
| 500 | `internal_error` |

Database errors are mapped by SQLSTATE without exposing SQL, constraint names or values.

## Resource groups

Health:
- `/healthz`: liveness, no dependencies.
- `/readyz`: database reachable and migrations at head. Returns 503 otherwise.

Auth:
- `/auth/config`, `/dev/users`, `/dev/login` (the dev routes are 404 unless dev login is enabled).
- `/me` (GET, PATCH).

Admin: `/admin/profiles`, plus `/roles` and `/status` per profile.

Registry and claims:
- Farmers and fields: `/farmers`, `/fields`, `/fields/validate`.
- Events: `/events`.
- Claims: `/claims`, `/claims/{id}`, `/claims/{id}/transitions`, `/claims/{id}/history`.

Processing:
- `/claims/{id}/assessment-jobs` returns **202** with the job. Clients poll `GET /jobs/{id}` until the job succeeds or fails.
- `/jobs`, `/jobs/{id}/cancel` (cancels queued jobs only).

Evidence and review:
- `/claims/{id}/assessments`, `/assessments/{id}`.
- `/assessments/{id}/reviews`.
- `/claims/{id}/discrepancies`, `/discrepancies/{id}/resolve`.

Artifacts: `/claims/{id}/artifacts` (multipart upload), `/artifacts/{id}/download-url`.

Reports: `/claims/{id}/reports`, `/reports/{id}/download-url`, `/reports/{id}/verify`.

Audit and operations: `/audit-logs` (admin; querying is itself audited), `/ops/job-health` (admin).

## Claim state machine (also enforced by a DB trigger)

```
draft --submit--> submitted --start_review--> under_review --approve|reject--> approved|rejected
draft|submitted|returned --withdraw--> withdrawn          under_review --return--> returned --submit--> submitted
```

Approve and reject require:
- a reason;
- no queued or running jobs (`evidence_pending`);
- no open discrepancies;
- a human review of the latest assessment, if one exists.

Approving or rejecting is always a human action. Jobs never change claim status.
