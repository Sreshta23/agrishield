# 01 — Baseline Inventory and Implementation Plan

_Prompt 01 deliverable. Evidence gathered 2026-12-06._

## Inventory (evidence-based)

| Item | Finding |
|---|---|
| Application code | None. Workspace `Agrisheild AI/` contained only `AgriShield_AI_Context_Engineering_Pack/` (AGENTS.md, README.md, 6 context docs, 18 prompts). |
| Git | No repository existed. `agrishield-ai/` was created and `git init`-ed for this work. |
| Env files / secrets | None found. |
| Tests / CI | None found. |
| Migrations / schema | None found. |
| MySQL/MariaDB references | None in code (no code existed). The context pack itself records that Supabase PostgreSQL supersedes a prior MySQL proposal. The repo is built PostgreSQL-only from the first commit; `scripts/check_no_mysql.py` guards against regressions. |
| Local toolchain | Git 2.55, Python 3.10 (system) + uv 0.12 (Python 3.12 installed via uv), Node 24 / npm 11. **No Docker, no system PostgreSQL.** |
| Local PostgreSQL | `pgserver` wheel runs a real PostgreSQL 16.2 locally without admin rights. PostGIS **not** available locally; not confirmed for client Supabase. |

Preserved behavior: the context pack is treated as read-only source of truth and is not modified.

## Scope confirmation

AgriShield AI produces **crop-damage evidence for human claim review**. AI output is decision support: it records model/data provenance and uncertainty and never sets a claim's final decision. Only authorized human reviewers approve or reject claims.

Database invariant: **Supabase-hosted PostgreSQL is the single authoritative relational database**. No MySQL/MariaDB, no SQLite anywhere (the app refuses non-PostgreSQL URLs, and tests run against real PostgreSQL).

## Implementation map

| Prompt | Repository area | Depends on | Verification |
|---|---|---|---|
| 01 Foundation | `docs/01_*` | context pack | this report |
| 02 Requirements/roles | `docs/02_requirements_and_roles.md` | 01 | each MVP requirement has an acceptance check mapped to tests |
| 03 Architecture | `docs/03_architecture.md` | 02 | diagrams match code modules |
| 04 Stack/repo | `backend/pyproject.toml`, `frontend/package.json`, `.env.example`, `.gitignore`, `README.md` | 03 | `uv sync`, `npm ci`, secret-scan of tree |
| 05 Schema/migrations | `backend/agrishield/models.py`, `backend/migrations/` | 04 | upgrade/downgrade/upgrade on empty PostgreSQL; model↔migration drift check; constraint tests |
| 06 AuthN/AuthZ | `backend/agrishield/auth/` | 05 | token validity/expiry/issuer/audience tests, role and cross-tenant denial tests |
| 07 RLS/DB access | `backend/migrations/versions/*rls*`, `docs/07_rls_and_db_access.md` | 05, 06 | policy tests as anon/owner/analyst/reviewer/admin/cross-tenant/disabled/server/service_role on PostgreSQL |
| 08 Storage | `backend/agrishield/storage/`, `services/uploads.py` | 05, 06 | upload validation, signed-URL expiry/tamper, checksum reconcile, retention tests |
| 09 API contracts | `backend/agrishield/api/`, `docs/openapi.json` | 06–08 | contract test (spec == implementation), status-code tests |
| 10 Frontend | `frontend/src/` | 09 | vitest, build, typecheck |
| 11 Flask/PostgreSQL | `config.py`, `extensions.py`, health/readiness | 05 | app starts on PostgreSQL, rollback tests, prod config guards |
| 12 Imagery pipeline | `backend/agrishield/pipeline/` | 08, 11 | fixtures: malformed geometry, no imagery, cloudy, partial, CRS mismatch, provider error |
| 13 Model | `backend/agrishield/ml/`, `docs/13_model_card.md` | 12 | metric/split unit tests; no accuracy claims |
| 14 Assessment/claims | `services/claims.py`, `services/assessments.py` | 06, 12, 13 | state-machine, idempotency, audit tests |
| 15 Reports/audit | `services/reports.py`, `services/audit.py` | 14 | report↔assessment-version match, checksum tamper detection |
| 16 Testing | `backend/tests/`, `docs/16_testing.md` | all | full suite run, ruff, bandit |
| 17 Security/privacy | `docs/17_threat_model.md`, `observability.py` | all | negative tests, log redaction tests |
| 18 Handoff | `docs/18_deployment_and_handoff.md` | all | clean-env setup rehearsal locally |

## Risks

1. **No client Supabase project available**: Supabase-specific behavior (`auth.uid()`, roles `anon`/`authenticated`/`service_role`, Storage API) is exercised against a local *shim* on real PostgreSQL. It must be re-verified on a client-owned Supabase staging project.
2. **No labeled training data**: the U-Net/ResNet-50 baseline can be defined but not trained or evaluated. The default inference engine is a transparent spectral-change heuristic, explicitly labeled as not a trained model.
3. **No approved imagery provider/credentials**: a deterministic synthetic fixture provider powers dev/test. Its outputs are flagged `synthetic` everywhere, including reports.
4. Workspace sits inside OneDrive: `.venv`/`node_modules` syncing may slow installs; consider moving the repo outside OneDrive.

## Client decisions needed (owner: client)

See `docs/02_requirements_and_roles.md#open-client-decisions` for the maintained list. Top blockers for production: Supabase org/project/region/plan, PostGIS approval, tenant model, farmer PII fields and consent basis, imagery provider approval, model validation dataset and acceptable error thresholds, claim workflow rules, deployment platform.
