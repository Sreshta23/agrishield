# AgriShield AI — Windows desktop package (design)

Date: 2026-12-10 · Status: approved by the developer (2026-12-10)

## 1. Intent

The client has a Windows laptop with **no Python, no Node.js, no developer tools**. Installing
`node_modules` and Python packages is the blocker. They must be able to run AgriShield **locally on that
laptop with every feature working exactly as it does on the developer's localhost today**, as long as the
laptop is online.

What the client does:

1. Double-clicks `AgriShield-Setup.exe` (one time).
2. Double-clicks the **AgriShield** desktop icon.
3. The browser opens at `http://localhost:5173` and the full app is there: login (demo roles), fields,
   boundary import, claims, live satellite assessment (Earth Engine S2 + S1), NDVI/NDWI/NDMI layers, dNBR burn,
   SAR flood layer, OpenCV damage zones, RF severity, U-Net preview, claim verification risk score, review,
   PDF reports, audit/integrity.
4. Closes the AgriShield window to stop it.

## 2. Goals, non-goals, anti-goals

**Goals**
- No Python, Node, uv, Git or compiler needed on the client laptop. Windows 10/11 64-bit + internet + a browser.
- Feature parity with today's localhost run (`start-agrishield.bat`).
- One process instead of three windows: API, job worker and website in one.
- Reproducible build: one script on the developer laptop produces the installer.

**Non-goals**
- Working without internet (DB, Storage, Auth are Supabase; imagery is Earth Engine; U-Net runs on the HF Space).
- Auto-update. A new version = a new installer.
- macOS / Linux.
- Running U-Net/torch on the client laptop.

**Anti-goals (failure even if it "works")**
- Any feature silently missing (e.g. Earth Engine falling back to fixture data, RF not loaded, U-Net layer absent)
  without a clear message.
- Secrets compiled into the website bundle, or the installer being published anywhere public.
- A setup that needs the client to open a terminal, edit files or install anything else.

## 3. Constraints found in the project

- Backend: Flask app factory `agrishield:create_app()`; Python 3.12; heavy native geo deps (rasterio/GDAL,
  geopandas/pyogrio, shapely, OpenCV, scikit-learn, earthengine-api, ReportLab).
- Job worker can already run as a thread in the API process: `RUN_EMBEDDED_WORKER=true`
  (`agrishield/embedded_worker.py`).
- Production server is gunicorn, which does **not** run on Windows → need a Windows WSGI server (waitress).
- Flask does **not** serve the React site today; Vite dev server proxies `/api` to Flask. The website calls
  relative `/api/...`, so serving the built `frontend/dist` from the same origin needs no CORS.
- The frontend bundle needs `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` at build time (public by design).
- Supabase Auth redirect allowlist already contains `http://localhost:5173/**` → serve the packaged app on
  **port 5173** so no Supabase dashboard change is needed.
- Earth Engine: localhost uses the developer's personal `earthengine authenticate` token, which the client laptop
  will not have. The package must use the **service account key** (`agrishield-render-ee`, file
  `backend/.gee-key.json`) like Render does (`GEE_SERVICE_ACCOUNT_KEY`).
- U-Net: use the HF ZeroGPU Space (`ML_PREVIEW_REMOTE_URL` + `ML_PREVIEW_REPORT`), as Render does. Config forbids
  setting both a local checkpoint and the remote URL.
- RF severity model: today `.env` points at `C:/agrishield-data/runs/rf-v1/...`; the package must ship those files
  inside the install folder (`models/rf-v1/`), like Render fetches them into `models/`.
- DB is already migrated on Supabase; the client app never runs migrations → ship only the app-role DB URL
  (`agrishield_api`), never the owner password (`MIGRATION_DATABASE_URL`).
- Experimental models (RF, U-Net) are only allowed with `APP_ENV=development` or `demo`; dev logins too.
  `demo` is "production-like" (TLS to DB, CORS allowlist, HSTS) — builder must confirm it starts cleanly on
  plain `http://localhost`; if not, use `development` with the same values as today's localhost.
- OneDrive folder quirks (read-only `.venv` files) affect the **build**, not the client: build in a folder outside
  OneDrive (e.g. `C:\agrishield-build`).

## 4. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| A | **Installer (Inno Setup) + portable Python runtime with packages pre-installed + pre-built React** | ~500 MB; native geo libs work as-is; few antivirus false positives | **Chosen** (developer agreed, 2026-12-10) |
| B | PyInstaller single `AgriShield.exe` | One neat file, but freezing GDAL/PROJ data, earthengine and geopandas is fragile; PyInstaller exes are often flagged by Windows Defender | Rejected |
| C | Electron/Tauri desktop shell | Same result plus 150 MB and new code | Rejected |
| — | Just use the Render site | Zero install, but client asked for a local run | Kept as fallback, not this project |

## 5. Design

### 5.1 What the install folder contains
```
C:\Program Files\AgriShield AI\   (or %LOCALAPPDATA%\Programs\AgriShield AI — no admin rights needed)
  runtime\            portable CPython 3.12 (python-build-standalone, the one uv downloads) with all backend
                      packages installed into its site-packages (no venv: venvs are not relocatable)
  app\agrishield\     backend package (+ gunicorn.conf.py not needed)
  web\                frontend/dist (built with VITE_* from the production Supabase project)
  models\rf-v1\       rf_severity.joblib + evaluation_report.json
  models\unet-ssl4eo-v1\evaluation_report.json   (report only; inference on the HF Space)
  config\agrishield.env   all settings (see 5.3)
  config\gee-key.json     Earth Engine service account key
  launcher.py, AgriShield.ico
```

### 5.2 New code in the repo
- `backend/agrishield/desktop.py` (or `scripts/desktop_launcher.py`): loads `config\agrishield.env` (paths
  resolved relative to the install folder), checks port 5173 is free, creates the app, serves it with
  **waitress** on `127.0.0.1:5173`, starts the embedded worker, opens the default browser at
  `http://localhost:5173`, keeps a small console window titled "AgriShield AI — close this window to stop".
  On startup failure: clear message in that window (no internet, port busy, bad key), and it stays open.
- Flask: serve the built website when a setting such as `WEB_DIST_DIR` is set — static files + SPA fallback to
  `index.html` for non-`/api` paths. Off by default, so Render and dev are unchanged.
- `backend/pyproject.toml`: optional extra `desktop = ["waitress>=3,<4"]`.
- `packaging/windows/`: `build.ps1` (or `.py`) + `AgriShield.iss` (Inno Setup script) + icon.

### 5.3 Settings in `config\agrishield.env`
Built by the build script from `backend/.env.render` (+ local overrides), never committed:
`APP_ENV` (demo, or development if 3 forbids), `RUN_EMBEDDED_WORKER=true`, `AUTH_DEV_LOGIN_ENABLED=true`
+ a fresh `AUTH_DEV_SIGNING_SECRET`, `DATABASE_URL` (app role, session pooler), `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY`, `AUTH_JWT_ISSUER`, `AUTH_JWKS_URL`, `STORAGE_BACKEND=supabase`,
`IMAGERY_PROVIDER=earthengine`, `GEE_PROJECT`, `GEE_SERVICE_ACCOUNT_KEY=config\gee-key.json`,
`RF_SEVERITY_MODEL/REPORT`, `ML_PREVIEW_REMOTE_URL`, `ML_PREVIEW_REPORT`,
`PUBLIC_API_BASE_URL=http://localhost:5173`, `CORS_ALLOWED_ORIGINS=http://localhost:5173`, `WEB_DIST_DIR=web`,
DB pool values copied from `render.yaml`.

### 5.4 Build (developer laptop)
One command, e.g. `packaging\windows\build.ps1`:
1. Copy repo to `C:\agrishield-build` (outside OneDrive).
2. `npm ci && npm run build && npm run check:bundle-secrets` in `frontend` (VITE values from `frontend/.env.render`).
3. `uv python install 3.12` → copy that standalone Python into `runtime\`; `uv pip install --python runtime\python.exe`
   the backend (`.[desktop]`, versions pinned from `uv.lock`, no dev deps, no torch).
4. Copy RF model files, U-Net report, GEE key, generate `agrishield.env`.
5. Strip `__pycache__`, tests; compile Inno Setup → `dist\AgriShield-Setup-<version>.exe`.

Installer: per-user install (no admin), desktop + Start-menu shortcut "AgriShield AI", uninstaller.
Unsigned → Windows SmartScreen shows "Windows protected your PC" → client clicks **More info → Run anyway**
(documented in a one-page client guide).

### 5.5 Testing
- Unit tests for the static-serving switch (on: `/` and `/claims/123` → index.html, `/api/...` unaffected; off: 404)
  and the launcher's env loading / port check. Existing 231 backend + 23 frontend tests stay green.
- **Clean-machine test:** install on a Windows account/laptop with no Python/Node on PATH (Windows 11 Home has no
  Windows Sandbox → use a second local user account with PATH checked, or another laptop). Run the full demo
  flow with each demo role (Admin, Analyst, Reviewer, Farmer): demo login → field → claim → live Earth Engine assessment → RF + U-Net + burn/SAR layers → verification
  → review → PDF → integrity check. Every layer must appear; any missing one is a failure (anti-goal).

## 6. Left to the builder
- Exact way to resolve relative paths in the env file; launcher as `.py` run by `runtime\python.exe` via the
  shortcut vs. a tiny stub exe (shortcut is enough).
- `demo` vs `development` APP_ENV (see constraints).
- Waitress thread count (Render uses gunicorn defaults; 4–8 threads is fine for one user).

## 7. Decisions
1. **Secrets on the client laptop: accepted by the developer (2026-12-10).** The installer holds the Supabase
   service-role key, app-role DB URL and Earth Engine service-account key from the developer's accounts. The
   installer is handed to the client privately, never published.
2. **Demo one-click logins: required (developer, 2026-12-10)** — Admin, Analyst, Reviewer and Farmer must all work
   on the client laptop. How it works today: `GET /api/v1/dev/users` lists every non-disabled profile in the
   database with its roles, `POST /api/v1/dev/login` issues a locally signed token. The four demo profiles live in
   the Supabase database, so the package gets them automatically once it points at that database with
   `AUTH_DEV_LOGIN_ENABLED=true`, its own `AUTH_DEV_SIGNING_SECRET` and an `APP_ENV` that allows dev login
   (development/demo). The clean-machine test signs in as each of the four roles and does that role's main task
   (farmer: own field/claim; analyst: run assessment; reviewer: accept/reject evidence + report; admin: users/roles).
4. **Shared data (builder's call, stated to the developer):** the client laptop, the public Render site and the
   developer's localhost all use the same Supabase database, so they see the same fields, claims and reports.
   Fine for a demo; if the client enters real farmer data, a separate Supabase project is a new request.
   **Confirmed by the developer (2026-12-10): demo use only, no real farmer data → shared database is OK.**
5. **Old code must not change (developer, 2026-12-10).** The developer's laptop keeps running the normal servers
   exactly as today. Everything in 5.2 is done with NEW files only: a separate package `backend/agrishield_desktop/`
   (launcher + website blueprint attached to the unchanged `create_app()`), `waitress` pinned in
   `packaging/windows/requirements-desktop.txt` instead of `pyproject.toml`/`uv.lock`, build output outside the repo,
   a new doc instead of edits to old docs. Work on branch `desktop-package`; `git diff` must show only added files.
   This replaces the `WEB_DIST_DIR` Settings field and the `pyproject.toml` extra described in 5.2.
3. **The client installs nothing besides AgriShield-Setup.exe.** Native DLLs that some wheels expect from the system
   (Microsoft Visual C++ runtime `msvcp140.dll` / `vcruntime140*.dll`) are shipped by the installer (VC++
   redistributable installed silently, or the DLLs placed next to `runtime\python.exe`). The clean-machine test
   must prove no extra install is needed.
