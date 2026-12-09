# 07 — Row Level Security and Database Access

## Access paths

| Path | Database role | Authorization |
|---|---|---|
| Flask API and worker | `agrishield_api` (custom, least privilege) | Flask policy layer (doc 06). RLS policy `server_api_all USING (true)` for this role only. |
| Supabase Data API with a user JWT (not used by the React app, but reachable if exposed) | `authenticated` | Deny-by-default RLS; SELECT-only policies below |
| Supabase Data API without a JWT | `anon` | No grants: denied |
| `service_role` | Supabase's BYPASSRLS role | **All table privileges revoked** by 0003. Used by nothing in this system's database path; the storage key is a separate concern (doc 08). |
| Migrations | Supabase `postgres` (owner) | Run by the release process only |

### Why the API role is RLS-exempt by policy, and the alternative

Flask authorizes every request against the trusted profile/role tables. The alternative evaluated was per-request `SET LOCAL ROLE authenticated` with `request.jwt.claims` set, so that RLS also applies to the API. It was not adopted for the MVP. The worker has no user identity. Writes need policy pairs per table (the decision fields alone would need complex `WITH CHECK` logic). And a mis-set GUC under transaction pooling is a silent cross-request risk.

The mitigations instead:
- `agrishield_api` is not BYPASSRLS, not the owner and not `service_role`. It has no DELETE/TRUNCATE/DDL, and column-limited UPDATE on evidence tables.
- The database triggers enforce state-machine, append-only and immutability rules for every role.
- `statement_timeout` is 15 s and `idle_in_transaction_session_timeout` is 60 s.

Revisit this if direct client database access is ever added.

## Grants to `agrishield_api` (every grant has a reason)

| Table | Privileges | Reason |
|---|---|---|
| organizations | SELECT, INSERT, UPDATE | resolve membership; seeding; rename (no delete) |
| profiles | SELECT, INSERT, UPDATE | JIT provisioning; display name; status changes by admin |
| roles | SELECT | reference data |
| profile_roles | SELECT, INSERT, UPDATE (revoked_at, revoked_by) | grant; revoke = timestamp only, history kept |
| farmers, agricultural_fields | SELECT, INSERT, UPDATE | registration and edits; soft delete via `deleted_at` |
| disaster_events | SELECT, INSERT, UPDATE | analyst event management |
| insurance_claims | SELECT, INSERT, UPDATE | intake and transitions (trigger-guarded) |
| claim_status_history | SELECT, INSERT | append-only history |
| processing_jobs | SELECT, INSERT, UPDATE | queue, leases, retries, status |
| satellite_acquisitions | SELECT, INSERT | provenance, append-only |
| artifacts | SELECT, INSERT, UPDATE (retention_state, retain_until, deleted_at) | metadata immutable; retention only |
| damage_assessments | SELECT, INSERT, UPDATE (review_status) | results immutable; review state only |
| assessment_reviews, reports | SELECT, INSERT | append-only, versioned |
| claim_discrepancies | SELECT, INSERT, UPDATE | open → resolved/dismissed |
| access_requests (0006) | SELECT, INSERT, UPDATE (status, decision_note, decided_by, decided_at) | self sign-up asks for a role; an admin decides; no DELETE, the request is kept |
| audit_logs (+ sequence USAGE) | SELECT, INSERT | append-only; admin queries |
| alembic_version | SELECT | readiness check compares the applied revision |

The `agrishield_private` helper functions are SECURITY DEFINER with `search_path = ''` (all names fully qualified). `EXECUTE` is revoked from PUBLIC and anon and granted only to `authenticated`, because its policies call them. They return booleans about the *caller* only.

## `authenticated` policies (SELECT only; no INSERT/UPDATE/DELETE grants)

Helpers in `agrishield_private`: `is_active_profile`, `has_org_role`, `is_active_member`, `is_staff`, `owns_farmer`, `can_read_claim`, `is_staff_for_assessment`, `is_admin_of_profile`. Each requires an **active** profile and **non-revoked** role.

- Farmers: their own farmer record, fields, claims and claim history.
- Staff: their org's rows.
- `access_requests`: a person reads only their own requests (`profile_id = auth.uid()`); admins decide through Flask, which audits it.
- `audit_logs`: no `authenticated` grant at all.
- Deleted artifacts and soft-deleted farmers/fields are hidden.

## Tests (`tests/test_pg_migrations_rls.py`, real PostgreSQL)

Covered:
- anon denied;
- owner farmer sees only their own rows; other farmers see nothing;
- staff see their own org only, never another org;
- disabled and revoked users see nothing; unknown subjects see nothing;
- `authenticated` cannot write and cannot read the audit log;
- `service_role` is denied; the server role sees everything;
- every public table has RLS enabled;
- the API role cannot DELETE, TRUNCATE, run DDL or update immutable columns (including `access_requests.requested_role`);
- access requests: owner-only reads, check constraints, one pending request per person and organisation.

**Caveat:** this ran against a local Supabase *shim* (`backend/db/supabase_local_shim.sql`: the roles plus `auth.uid()` reading `request.jwt.claims`). Re-run the suite against a Supabase staging project with `TEST_DATABASE_URL` before production.
