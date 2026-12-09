# 02 — Requirements, Roles, and Acceptance Criteria

Status legend: **MVP** = implemented in this repository; **Later** = planned, not implemented. Requirement IDs are referenced from tests (`grep -r "REQ-" backend/tests`).

## Roles (per organization)

Roles are server-authoritative rows in `profile_roles` (scoped to an organization). JWT role/metadata claims are **ignored** for authorization.

| Role | Purpose |
|---|---|
| `farmer` | Owns farmer record(s) linked to their profile; registers own fields; drafts/submits/withdraws own claims. |
| `analyst` | Onboards farmers/fields, records disaster events, requests imagery/assessment jobs, uploads evidence, flags discrepancies, generates reports. Cannot decide claims. |
| `reviewer` | Starts review, reviews (accepts/corrects/rejects) AI assessments, resolves discrepancies, returns/approves/rejects claims. Makes the **human** decision. |
| `admin` | Manages profile status and role assignments in the org, reads audit logs and job health. Does **not** decide claims unless also assigned `reviewer`. All admin actions are audited. |

A new identity that signs in is auto-provisioned as a `pending` profile with **no roles**; only `/me` works until an admin activates it and grants a role (role approval process is a client decision).

## Role/permission matrix

Every row is enforced in Flask (`agrishield/auth/policy.py`) and, for direct Supabase Data API reads, by RLS (`docs/07_rls_and_db_access.md`). All access is additionally limited to the caller's organization(s); other-org objects return **404** (no existence disclosure). Disabled profiles receive **403** on every route.

| Object / action | farmer | analyst | reviewer | admin |
|---|---|---|---|---|
| Read own profile (`/me`) | ✓ | ✓ | ✓ | ✓ |
| List/manage profiles, roles, status | – | – | – | ✓ (own org) |
| Create farmer record | – | ✓ | – | ✓ |
| Read farmer records | own only | org | org | org |
| Create/edit field | own farmer only | org | – | – |
| Read fields | own | org | org | org |
| Create/edit disaster event | – | ✓ | – | – |
| Read events | org | org | org | org |
| Create/edit draft claim | own | org (on behalf) | – | – |
| Submit / resubmit claim | own | org | – | – |
| Withdraw claim | own | – | – | – |
| Start review / return / approve / reject | – | – | ✓ (not own claim) | – |
| Read claims + status history | own | org | org | org |
| Request processing job / cancel queued job | – | ✓ | ✓ | – |
| Read jobs, acquisitions, assessments, discrepancies | – | org | org | org |
| Review assessment (accept/correct/reject evidence) | – | – | ✓ | – |
| Create discrepancy | – | ✓ | ✓ | – |
| Resolve/dismiss discrepancy | – | – | ✓ | – |
| Upload evidence artifact | – | ✓ | ✓ | – |
| Download artifacts (signed URL) | – | org | org | – |
| Generate report | – | ✓ | ✓ | – |
| Download/verify report | – | ✓ | ✓ | ✓ |
| Read audit log, job health | – | – | – | ✓ |

Farmers seeing assessments/reports of their own claim is a **client decision** (default: not visible; farmers see status and human decision reason).

## Journeys and acceptance criteria (MVP)

### J1 Field registration (farmer / analyst)
- REQ-F1 Boundary submitted as GeoJSON Polygon/MultiPolygon in EPSG:4326 (lon,lat order) via map drawing or pasted GeoJSON. **Accept:** invalid JSON, wrong type, self-intersection, < 4 positions, unclosed ring, out-of-range or swapped coordinates, area < 100 m² or > 10 000 ha → `422` with a specific message; valid → `201` with geodesic `area_m2` and `area_method`.
- REQ-F2 Field area is geodesic (WGS84 ellipsoid via pyproj `Geod`), never degree-based. **Accept:** 1 km × 1 km square at the equator ≈ 1 000 000 m² (±0.5 %).
- REQ-F3 A farmer cannot create a field for another farmer's record. **Accept:** `403`/`404`.

### J2 Event and claim intake
- REQ-C1 Analyst records disaster events (type, dates; end ≥ start). **Accept:** DB check constraint + `422`.
- REQ-C2 Claim drafts reference a field and event in the same org; claim number unique per org. **Accept:** cross-org field id → `404`.
- REQ-C3 State machine (only these transitions; DB trigger enforces as well):
  `draft→submitted`, `draft→withdrawn`, `submitted→under_review`, `submitted→withdrawn`, `under_review→returned`, `under_review→approved`, `under_review→rejected`, `returned→submitted`, `returned→withdrawn`. Terminal: approved, rejected, withdrawn. **Accept:** any other transition → `409 invalid_transition`; DB rejects direct invalid updates.
- REQ-C4 Transitions require `expected_version` (optimistic lock) and accept an `Idempotency-Key`; replay with the same key returns the same result; stale version → `409 version_conflict`.
- REQ-C5 Return/approve/reject require a non-empty reason. Approve additionally requires: no open discrepancies, and if any assessment exists the latest one is human-reviewed. A reviewer cannot decide a claim whose farmer record is linked to their own profile.
- REQ-C6 No code path lets a model or job set `approved`/`rejected`. **Accept:** test asserts job handlers never call the transition service; decision fields only set by reviewer transitions.

### J3 Imagery processing (analyst / reviewer)
- REQ-P1 Job submission is asynchronous: `202` with job id; requires `Idempotency-Key`; same key + same params → same job (`200`), same key + different params → `409`.
- REQ-P2 Job states `queued→running→succeeded|failed`, `queued→cancelled`; transient provider errors retry with exponential backoff up to `max_attempts`; expired worker leases are reclaimed; permanent errors fail with a safe `error_code`.
- REQ-P3 No eligible imagery, full cloud cover, or partial coverage produce explicit outcomes (`no_eligible_imagery`, `insufficient_valid_coverage`) or recorded coverage limitations; never silent success.
- REQ-P4 Every acquisition and assessment records provider, scene/source ids, acquisition time, cloud/coverage metrics, processing parameters, code version, model name/version, dataset version, and output checksums. Synthetic fixture data is flagged `synthetic: true`.

### J4 Analyst/reviewer evidence review
- REQ-R1 Assessment shows pre/post dates, coverage, affected area with **uncertainty range**, severity, confidence, limitations, and provenance; map compares pre/post NDVI and damage mask overlays.
- REQ-R2 Reviewer actions (accept / correct area+severity / reject evidence) are append-only versions with notes, actor, timestamp, and audit event; the original model output is never overwritten.
- REQ-R3 Discrepancies (category, severity, evidence) can be created and resolved with a note.

### J5 Reports
- REQ-E1 PDF evidence report includes claim/field identifiers, acquisition dates, provenance, model/code versions, area method, uncertainty, reviewer actions, human decision (separately labeled), generation time, and manifest checksum; user-controlled text is escaped.
- REQ-E2 Report records store the assessment id+version and review id they were built from, plus PDF SHA-256; verify endpoint detects tampering.
- REQ-E3 Report excludes farmer name/contact (only external reference).

### J6 Administration and audit
- REQ-A1 Admin activates/disables profiles and grants/revokes roles within own org; cannot modify own roles/status (prevents self-lockout and self-escalation).
- REQ-A2 Audit events (actor, action, target, time, correlation id, redacted metadata) for all writes, transitions, downloads, exports, and admin actions; `audit_logs` is append-only (grants + trigger).

## Non-functional requirements (MVP targets; client to confirm)

| Area | Requirement / acceptance |
|---|---|
| Accessibility | WCAG 2.1 AA intent: keyboard-operable flows, skip link, labeled controls, status shown by text+icon not color alone, GeoJSON text alternative to map drawing. Verified by component tests on semantics; full audit **Later**. |
| Performance | API p95 < 500 ms for list/detail at 10k claims/org (to be measured, `docs/18`); assessment job for one field < 2 min on fixture data. |
| Privacy | Farmer PII limited to external reference + optional display name; no PII in logs; signed URLs ≤ 5 min; retention states on artifacts. |
| Availability | Health (`/healthz`) and readiness (`/readyz`) endpoints; job retries; client to set SLA/RPO/RTO. |
| Failure behavior | Safe error envelope with `request_id`, no stack traces/SQL/keys; provider outage → job retry then `failed` with safe code; DB outage → `503` from readiness and `503 service_unavailable` from API. |

## Later scope (not implemented)
Field-agent role, claim assignment queues, farmer-visible assessments, Sentinel-1 production ingestion, Earth Engine integration, trained/evaluated segmentation model, notifications, offline mobile capture, PostGIS spatial queries, multi-language UI, PDF/UA tagged PDFs, malware scanning integration.

## Open client decisions
Owner for all: **client product owner**, with engineering input.

1. Supabase org/project ownership, region, plan, PITR/backups, RPO/RTO.
2. PostGIS approval (current design: validated GeoJSON + server-side geodesy).
3. Tenant model (current design: organizations with per-org roles) and whether analysts/reviewers need explicit assignment rather than org-wide access.
4. Farmer PII fields, consent/legal basis, retention periods, deletion/export rights.
5. Whether farmers see assessments/reports for their own claims.
6. Claim approval preconditions (current: reviewed latest assessment + no open discrepancies) and whether the AI assessment is optional for decisions.
7. Imagery provider approval (Copernicus/Earth Engine/commercial), quotas, terms.
8. Model validation dataset, label protocol, acceptable error thresholds.
9. Identity provider (Supabase Auth vs. other OIDC) and account lifecycle.
10. Deployment platform, monitoring vendor, release approvers, incident contacts.
