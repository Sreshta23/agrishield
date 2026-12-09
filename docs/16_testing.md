# 16 — Testing and Quality

## Environment

- Backend tests run against **real PostgreSQL**, never SQLite. They use `TEST_DATABASE_URL` (an owner URL for a disposable cluster) if set. Otherwise they start an embedded PostgreSQL 16.2 via `pgserver` (a dev dependency) under `%LOCALAPPDATA%\agrishield\pgdata` or `AGRISHIELD_PGDATA`.
- Each test module gets a fresh database: the Supabase shim, then migrations to head. The app connects as `agrishield_api`, exactly as in production.
- External providers are mocked or synthetic: the fixture imagery provider, Supabase Storage via `requests-mock`, and JWKS via a fake client. No external service is called.

## Commands

```bash
# backend (from backend/)
uv sync                                    # on OneDrive folders: UV_LINK_MODE=copy uv sync
uv run pytest -q                           # all tests (unit + PostgreSQL integration)
uv run pytest -q -m "not postgres"         # unit only
uv run ruff check agrishield tests ../scripts && uv run ruff format --check agrishield tests
uv run bandit -q -r agrishield
uv run pip-audit --skip-editable
python ../scripts/check_no_mysql.py
# re-run against a Supabase staging project (owner URL of a disposable/branch database):
TEST_DATABASE_URL=postgresql://postgres:<pw>@<host>:5432/postgres?sslmode=require uv run pytest -q -m postgres

# frontend (from frontend/)
npm ci && npm run typecheck && npm test && npm run build && npm run check:bundle-secrets && npm audit
```

## Latest results (run 2026-12-08 on Windows 11, Python 3.12, Node 24)

| Check | Result |
|---|---|
| Backend pytest | **231 passed, 2 skipped** (the two torch tests; they pass in the GPU environment) |
| ruff check / format | clean |
| Frontend tsc / vitest | clean / **23 passed** |
| OpenAPI contract | regenerated (`docs/openapi.json`) |
| Live Earth Engine | `flask gee check` passed with a real Cloud project; two live labelled-event runs (doc 13) |
| Browser | full demo journey driven in Chrome (farmer → analyst → reviewer → PDF → integrity check); two UI bugs found and fixed (OSM tiles needed a Referer; the damage-zone layer id was not exposed) |

Not re-run on 2026-12-08: bandit, pip-audit, npm audit, production build, bundle-secrets. Run them before release.

## Results at handoff (run 2026-12-06 on Windows 11, Python 3.12, Node 24)

| Check | Result |
|---|---|
| Backend pytest | **181 passed, 2 skipped** (both skips need the optional torch extra; they pass in the GPU environment: `tests/test_unit_ml.py` + `tests/test_unit_ml_preview.py`, 17 passed) |
| ruff check / format | clean |
| bandit | no issues (9 low findings, all `assert`s used as guards, were fixed by replacing them with explicit errors) |
| pip-audit | no known vulnerabilities (pytest was upgraded 8.4 → 9.2 for PYSEC-2026-1845) |
| check_no_mysql | OK |
| Frontend tsc / vitest / build | clean / **19 passed** / built |
| check:bundle-secrets | OK |
| npm audit | 0 vulnerabilities |
| End-to-end smoke | API + separate worker process + Vite proxy + PostgreSQL: submit → review → job → assessment layers (PNG via signed URL) → review → approve → report → verify → PDF download, all as expected |

## Coverage map

| Area | Tests |
|---|---|
| Geometry, area, CRS, config, URL normalization | `test_unit_config_geometry.py` |
| JWT verification | `test_unit_tokens.py` |
| Uploads, storage signing, Supabase storage client | `test_unit_uploads_storage.py` |
| Pipeline scenarios, reproducibility, log redaction | `test_unit_pipeline_observability.py` |
| ML metrics, leakage-safe splits, evaluation report, model gate | `test_unit_ml.py` |
| Migrations up/down/up, drift, triggers, grants, RLS matrix, no-MySQL | `test_pg_migrations_rls.py` |
| AuthN/AuthZ negative cases, tenancy, roles, pending/disabled/revoked | `test_api_auth.py` |
| Full claim workflow, idempotency, versions, decisions, reports, tamper detection | `test_api_workflow.py` |
| Retries/backoff, leases, cancel, graceful stop, storage links, retention, OpenAPI contract, CORS, rate limit, DB outage | `test_api_jobs_storage_contract.py` |
| Transaction rollback and safe errors | `test_api_rollback.py` |
| Burn layer (dNBR), Earth Engine provider (fake client), OpenCV zones, GIS import, RF features, claim verification | `test_unit_burn.py`, `test_unit_sar_flood.py`, `test_unit_earthengine.py`, `test_unit_postprocess.py`, `test_unit_boundary_import.py`, `test_unit_rf_severity.py`, `test_unit_verification.py` |
| Frontend client, geometry helpers, components, role-aware shell | `frontend/src/test/*` |

## Not run, or known gaps

- Nothing ran against a real Supabase project (RLS, the pooler, Storage, Auth): there was no access, and creating one would incur cost or account creation.
- The Earth Engine provider's unit tests use a fake client; live runs were manual (doc 13), not part of pytest.
- ML: only a pilot model has been trained (42 tiles from 2 dataset shards, see doc 13). Its metrics are not reliable, and it has no approved evaluation report. The torch tests (U-Net forward pass, preview checksum and padding) pass in the separate GPU environment `C:\agrishield-ml\.venv` and are skipped in the default backend environment.
- Browser check was a manual, driven demo; no axe or screen-reader audit, no Playwright E2E.
- No load testing beyond the single-query plan and pipeline timing measurements in docs 05 and 12.
- No CI pipeline is configured: there is no remote repository or CI provider. Running the command list above in CI is the first release-checklist item.
