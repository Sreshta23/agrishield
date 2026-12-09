# AgriShield AI

AgriShield AI is satellite-evidence decision support for crop-loss insurance claims. Farmers and analysts register fields and claims. A worker compares before and after imagery for the claimed field. Reviewers inspect the evidence (area estimate with an uncertainty range, provenance, limitations), record reviews and discrepancies, and **make the decision themselves**. Every step is audited, and evidence reports are tamper-evident.

> Status: MVP codebase, verified locally. Imagery comes from Google Earth Engine (Sentinel-2 + Sentinel-1, `IMAGERY_PROVIDER=earthengine`) or the synthetic fixture provider for development. The official area estimate is a transparent NDVI-change rule; the U-Net and Random Forest models are trained on CropDamage-Bench and reported in `docs/13_model_card.md`, but **no model is approved as evidence yet**. Not deployed. See `docs/18_deployment_and_handoff.md` for what remains.

## Stack (and why)

| Layer | Choice | Reason |
|---|---|---|
| Database | **Supabase PostgreSQL** (only) | Client requirement; RLS, managed backups/PITR, Auth integration |
| API | Flask 3, Flask-SQLAlchemy/SQLAlchemy 2, psycopg 3, Flask-Migrate (Alembic), pydantic 2 | Requested stack; typed validation produces the OpenAPI contract |
| Geo / imagery | shapely 2, pyproj (geodesic area), rasterio/GDAL, GeoPandas (GIS file import), OpenCV (damage zones), numpy | Standard, well-tested geospatial libraries; no PostGIS dependency until approved |
| Satellite data | Google Earth Engine Python API: Sentinel-2 L2A (B03/B04/B08/B11 + SCL cloud mask), Sentinel-1 GRD (VV/VH) | Free for research; one API for optical and SAR |
| Vegetation analysis | NDVI, NDMI, NDWI change; dNBR burn scars (B12); Sentinel-1 flood water (VV change) | Crop health, moisture, flooding and fire signals |
| AI models | U-Net with ResNet-50 encoder (PyTorch, pixel segmentation); Random Forest (scikit-learn, severity: none/low/moderate/high/severe) | Abstract requirement; trained and evaluated on CropDamage-Bench with event-grouped splits |
| Claim verification | Rule-based comparison of the farmer's claimed area/level with the satellite result (risk score, verdict, recommendation) | Explainable fraud / over-claim screening; never decides |
| Reports | ReportLab | Deterministic PDFs (checksummable) |
| Auth | Supabase Auth JWT verified in Flask (PyJWT + JWKS) | Identity from Supabase; authorization stays in Flask and PostgreSQL |
| Storage | Supabase Storage (private bucket) behind a storage interface | Signed URLs; local backend for development |
| Jobs | PostgreSQL queue (`FOR UPDATE SKIP LOCKED`) + worker process | No extra infrastructure; transactional with the data |
| Frontend | React 19, Vite, TypeScript, Tailwind 4, React Leaflet, TanStack Query | Requested stack; accessible map and evidence UI |
| Tooling | uv, ruff, bandit, pip-audit, pytest (+ embedded PostgreSQL via `pgserver`), vitest | Reproducible, fast; tests run against real PostgreSQL |

## Repository layout

```
backend/    agrishield/ (api, auth, services, pipeline, storage, ml, worker, cli), migrations/, tests/, db/ (local Supabase shim), scripts/
frontend/   src/ (api client, auth, pages, components, tests), scripts/check-bundle-secrets.mjs
docs/       01–18 design, operations and handoff docs, plus openapi.json
scripts/    check_no_mysql.py
```

The source requirements are in the context pack at `../AgriShield_AI_Context_Engineering_Pack/`.

## Run locally (Windows/macOS/Linux; Python 3.12 + uv, Node 20+)

```bash
# 1. Backend dependencies (repos inside OneDrive: prefix uv commands with UV_LINK_MODE=copy)
cd backend && uv sync

# 2. Local PostgreSQL (embedded, dev only) with the Supabase role shim; prints the URLs for .env
uv run python scripts/local_postgres.py --db agrishield_dev

# 3. Create backend/.env from .env.example: APP_ENV=development, the two URLs printed above,
#    AUTH_DEV_LOGIN_ENABLED=true, AUTH_DEV_SIGNING_SECRET=<random ≥32 chars>,
#    STORAGE_SIGNING_SECRET=<random>, CORS_ALLOWED_ORIGINS=http://localhost:5173,
#    PUBLIC_API_BASE_URL=http://localhost:5173
uv run flask --app agrishield db upgrade
uv run flask --app agrishield dev enable-api-login     # local cluster only
uv run flask --app agrishield dev seed                # demo org, 4 users (admin/analyst/reviewer/farmer), 1 draft claim

# 4. Run (three terminals)
uv run flask --app agrishield run --port 5000
uv run flask --app agrishield worker run
cd ../frontend && npm ci && npm run dev               # http://localhost:5173 → "Local development login"
```

Demo journey:
1. As the farmer (Fen), submit `CLM-DEMO-000001`.
2. As the reviewer (Rui), click Start review.
3. As the analyst (Ana), request an assessment and watch the job finish.
4. As Rui, review the evidence on the map, record a review, approve with a reason, then generate and verify a report.

## Checks

See `docs/16_testing.md` for the full list and the latest results. Quick version:

```bash
cd backend && uv run pytest -q && uv run ruff check agrishield tests ../scripts && python ../scripts/check_no_mysql.py
cd frontend && npm run typecheck && npm test && npm run build && npm run check:bundle-secrets
```

## Key documents

| Topic | Doc |
|---|---|
| Baseline, plan, roles, requirements and open client decisions | 01, 02 |
| Architecture | 03 |
| Database / RLS | 05, 07 |
| Auth | 06 |
| Storage | 08 |
| API | 09 + `openapi.json` |
| UI | 10 |
| Operations | 11 |
| Imagery pipeline | 12 |
| Model card | 13 |
| Assessment / reports / audit | 14_15 |
| Testing | 16 |
| Threat model | 17 |
| Deployment and handoff | 18 |

## Ground rules

- No MySQL/MariaDB (enforced by `scripts/check_no_mysql.py`).
- No secrets in git or in `VITE_*` variables.
- AI output is decision support; authorized people decide.
