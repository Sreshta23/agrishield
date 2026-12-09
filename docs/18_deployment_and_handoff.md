# 18 — Release, Deployment and Handoff

**A public demo is deployed (see below); nothing is deployed for production.** No accounts were created and no costs were incurred. Every production resource is owned and approved by the client: Supabase organisation and project, storage, compute, domain, billing, secret manager and monitoring. Verify current Supabase plan limits, pricing and pooler connection caps with the client before sizing.

## Environments

The client creates separate projects for dev, staging and prod; there is no shared database. Each has its own:
- Supabase project and keys;
- private bucket;
- `agrishield_api` password;
- CORS origins and domain.

Staging gets restored copies only after PII review.

## Deployment steps (placeholders in `<>`)

1. **Supabase (client).** Create the project in the agreed region. Enable PITR/backups to meet the agreed RPO/RTO. Create the private bucket `agrishield-private`. Configure Auth (providers, MFA for staff, redirect URLs).
2. **Migrate** from a release runner, never from the app:
   ```bash
   cd backend && MIGRATION_DATABASE_URL='postgresql+psycopg://postgres.<ref>:<owner-pw>@<pooler-host>:5432/postgres?sslmode=require' \
     uv run flask --app agrishield db upgrade
   ```
   Then once, as owner: `ALTER ROLE agrishield_api LOGIN PASSWORD '<secret>';`
3. **API** (container or PaaS, Linux, `uv sync --extra server --no-dev`), configured as below. Run `gunicorn 'agrishield:create_app()'` behind HTTPS, and set `TRUSTED_PROXY_COUNT`.

   Settings:
   - `APP_ENV=production`
   - `DATABASE_URL=postgresql+psycopg://agrishield_api.<ref>:<pw>@<pooler-host>:<5432|6543>/postgres?sslmode=require`
   - `DB_POOLER_MODE=<session|transaction>`
   - `AUTH_JWT_ISSUER=https://<ref>.supabase.co/auth/v1`
   - `AUTH_JWKS_URL=https://<ref>.supabase.co/auth/v1/.well-known/jwks.json`
   - `CORS_ALLOWED_ORIGINS=https://<app-domain>`
   - `PUBLIC_API_BASE_URL=https://<api-domain>`
   - `STORAGE_BACKEND=supabase`, `SUPABASE_URL=https://<ref>.supabase.co`, `SUPABASE_SERVICE_ROLE_KEY=<secret manager>`
   - `RATELIMIT_STORAGE_URI=<redis://…>`
   - `IMAGERY_PROVIDER=<approved provider>`: production refuses `fixture`, and no real provider exists yet (blocker)
   - `CODE_VERSION=<git sha>`
4. **Worker:** same image and settings, command `flask --app agrishield worker run`, at least 2 replicas. Size memory from doc 12's measurements plus provider downloads.
5. **Frontend:** `npm ci && npm run build && npm run check:bundle-secrets`. Serve `dist/` from a static host or CDN with SPA fallback, HTTPS and a CSP. Build-time variables: `VITE_API_BASE_URL`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, `VITE_MAP_TILE_URL`.
6. **Smoke test:**
   - `/readyz` returns 200;
   - sign in;
   - pending user → admin grants a role;
   - claim → job → review → decision → report verify;
   - check the logs contain no tokens.
7. **Schedules:** `retention sweep` (daily, once periods are decided) and `retention reconcile` (weekly).

## Public demo on Render + Hugging Face (`APP_ENV=demo`), all free

Chosen by the project owner on 2026-12-09 so that viva judges can use the system at no cost and without a card.
It is a demonstration deployment, not a production one.

**Live (2026-12-09):** website https://agrishield-795i.onrender.com, API https://agrishield-api-fjnj.onrender.com (`/healthz`, `/readyz`), U-Net Space `chithalurihemanth972/agrishield-unet`. End-to-end check on the live site: a Shikarpur flood claim ran the baseline, Random Forest, OpenCV zones, dNBR, Sentinel-1 flood layer and the U-Net preview (via the Space) in about 46 s.

**What `APP_ENV=demo` means** (`config.py`, tests in `tests/test_unit_demo_env.py`):
- Hardened like production: database URLs must use `sslmode=require`; CORS is an explicit allowlist; object storage
  must be the private Supabase bucket; the synthetic imagery provider is refused; HSTS is sent.
- Keeps the one-click demo roles (Ada, Ana, Fen, Rui). **Anyone with the link can open the Admin role**, so the demo
  must hold demo data only, never real farmers' data.
- Runs the unapproved models (Random Forest severity, U-Net preview) as experimental evidence with their
  "not evidence / pending client review" labels. Their reports stay `pending_client_review`; nothing is approved.
- `staging` and `production` still refuse demo login and unapproved models.

**Layout** (`render.yaml`, `deploy/hf-unet-space/`):

| Part | Host (free) | Notes |
|---|---|---|
| Website | Render static site `agrishield` | `/api/*` is rewritten to the API service (same origin) |
| API + job worker | Render web service `agrishield-api`, Singapore | one gunicorn process; the worker is a thread (`RUN_EMBEDDED_WORKER=true`, `agrishield/embedded_worker.py`) |
| Baseline, dNBR, Sentinel-1, OpenCV zones, Random Forest | inside the API process | measured: backend stack 223 MB, with RF 296 MB (512 MB limit) |
| U-Net preview | Hugging Face Gradio Space (ZeroGPU) | `RemoteUNetPreviewModel` sends the [10, H, W] stack; the Space answers with probabilities, the checkpoint SHA-256 (checked against the report) and the device. GPU while the daily free quota lasts, CPU otherwise (0.08 s for a 93 x 101 tile). Output identical to the local model (max difference 0). |
| Database, storage, model files | Supabase Mumbai | RF bundle and reports in `agrishield-private/models/`, fetched at build by `scripts/model_files.py` and checked against `bundle_sha256` |
| U-Net checkpoint | private Hugging Face model repo | read by the Space with its `HF_TOKEN` secret |

Measured on torch + U-Net in one process: about 990 MB, which is why the U-Net runs on Hugging Face and not on Render.
Free-plan limits to tell the audience: the Render API sleeps after 15 minutes without traffic (first request then
takes about a minute); the Space sleeps when unused; ZeroGPU free quota is a few minutes a day (CPU fallback covers it).

**Least privilege:** the API connects as `agrishield_api` only; the schema-owner password stays on the laptop and
migrations run from there. Earth Engine uses a service-account key stored as the Render Secret File `gee-key.json`.

**Steps:**
1. Push the repository to a private GitHub repo (secrets and model files are git-ignored).
2. `python scripts/model_files.py upload C:/agrishield-data/runs` (laptop, once per model version).
3. Hugging Face: private model repo with `checkpoint.pt`; Space from `deploy/hf-unet-space/` (Gradio, ZeroGPU) with
   variable `MODEL_REPO` and secret `HF_TOKEN` (read access).
4. Render: New > Blueprint from the GitHub repo. Then `python deploy/render/make_render_env.py <site-url> <space-url>`
   writes `backend/.env.render` and `frontend/.env.render` (git-ignored); paste each with "Add from .env", and add the
   Secret File `gee-key.json`.
5. Supabase Auth: add the site URL to Site URL / redirect URLs.

## Release checklist

- [ ] CI runs every command in doc 16, with a green result on the release commit
- [ ] PostgreSQL integration suite re-run against **staging Supabase** (`TEST_DATABASE_URL`)
- [ ] Migration rehearsed on staging from a restored prod-like snapshot; downgrade path or forward fix agreed
- [ ] Restore drill on staging (PITR to a timestamp), with timings recorded against RTO
- [ ] Secrets only in the secret manager; `.env` absent from images; bundle scan OK
- [ ] RLS/grant check on staging: `anon`/`authenticated` denied writes; `service_role` has no table grants
- [ ] Alerts wired (doc 11) and on-call contacts set
- [ ] Client sign-off: decisions 1–10 (doc 02); model or heuristic use approved; imagery provider terms
- [ ] Accessibility check (axe and a manual screen-reader pass) on the main journeys
- [ ] Production acceptance signed by the client

## Recovery runbook (summary)

| Situation | Action |
|---|---|
| Bad release (app) | Roll back to the previous image; migrations are backward-compatible within a release by policy (additive first, then remove in a later release) |
| Bad migration | Stop workers → `flask db downgrade <prev>` if data-safe, otherwise forward fix; for data damage, PITR restore to before the migration |
| Data loss or corruption | Supabase PITR into a new project → verify (row counts, `report verify`, `retention reconcile`) → switch `DATABASE_URL` |
| Stuck jobs | `/ops/job-health` (stale leases) → leases expire and other workers reclaim automatically; cancel queued jobs via the API |
| Storage object missing | `retention reconcile` lists missing or mismatched objects; restore from bucket backup if the client enabled one |
| Credential leak | Doc 17 rotation runbook |

The local rehearsal (doc 05) verified `pg_dump`/`pg_restore` correctness only; it is not the Supabase PITR procedure.

## Owner matrix

| Area | Owner |
|---|---|
| Supabase project, billing, backups, Auth config | Client-Ops |
| Secrets and rotation | Client-Sec |
| Imagery provider contract and quotas | Client product owner |
| Model validation and approval | Client domain lead + data science |
| Retention, consent, DSAR | Client-DPO |
| Releases and approvals | Client release manager (Eng prepares) |
| Application code until handover | Eng |

## Budget inputs (for the client to price)

- Supabase plan tier, PITR add-on, database size, egress and storage GB.
- Compute: API instances and worker replicas (CPU/RAM per doc 12, ~60 MB per 3 000 ha field plus provider buffers).
- Imagery provider costs per scene/km², and quota.
- Map tile provider.
- Monitoring/SIEM, and a shared rate-limit store (Redis).

## Known limitations at handoff

1. Synthetic imagery only. A real provider is required, and production refuses `fixture`.
2. Damage estimate: an unvalidated heuristic. U-Net untrained; ML evaluation not done.
3. Not verified on real Supabase: RLS through PostgREST, the pooler, the Storage API, Auth JWKS.
4. No malware scanning, no CI, no browser/E2E or accessibility audit, no load test.
5. Farmers do not see assessments or reports (default pending decision 5).
6. Local development data lives under OneDrive. The Python venv inside OneDrive hit file-lock errors during `uv sync`; moving the repo outside OneDrive, or using `UV_LINK_MODE=copy`, is recommended.
