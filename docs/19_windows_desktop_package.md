# 19. Windows desktop package (no Python, no Node.js on the client laptop)

AgriShield AI can be handed to a client as one installer, `AgriShield-Setup-<version>.exe`. The client installs it
like any Windows program, double-clicks **AgriShield AI** on the desktop, and the full app opens in the browser at
`http://localhost:5173`, with every feature of the developer's localhost:

- the four one-click demo roles: Admin, Analyst, Reviewer, Farmer
- fields, GIS boundary import, claims, live Earth Engine assessments (Sentinel-2 + Sentinel-1)
- NDVI/NDWI/NDMI, dNBR burn, SAR flood, OpenCV damage zones, Random Forest severity, U-Net preview (Hugging Face Space)
- claim verification risk score, reviews, PDF reports, integrity check, audit log

The laptop needs **Windows 10/11 64-bit, internet and a browser**. Nothing else gets installed: the installer
carries its own Python 3.12, every library, the built website, the RF model and the Visual C++ runtime DLLs.

It is the **demo** setup (`APP_ENV=demo`): it uses the same Supabase database, storage, Earth Engine account and
U-Net Space as the Render demo, so the laptop, the Render site and the developer's localhost all see the same data.
Fine for demonstrations; real farmer data would need a separate Supabase project.

## 1. For the client

1. Copy `AgriShield-Setup-0.1.0.exe` (about 165 MB) to the laptop and double-click it.
2. Windows may show **"Windows protected your PC"** (the installer is not code-signed). Click **More info**, then
   **Run anyway**. This appears only for the installer.
3. Click **Next → Install**. No administrator password is needed. It installs to
   `C:\Users\<you>\AppData\Local\Programs\AgriShield AI` (about 790 MB).
4. Double-click **AgriShield AI** on the desktop (or in the Start menu). A small black window opens
   ("AgriShield AI - close this window to stop") and the browser opens the app after a few seconds.
5. Click one of the demo roles on the sign-in page: **Admin**, **Analyst**, **Reviewer** or **Farmer**.
6. To stop the app, close the black window. To remove it: Windows Settings → Apps → AgriShield AI → Uninstall.

| Problem | What to do |
|---|---|
| "Internet connection or database not reachable" | Connect to the internet, close the window, start AgriShield again. |
| "Port 5173 is used by another program" | Another program (often a development server) uses the port. Close it and start again. |
| Double-clicked the icon twice | Nothing breaks: the second start just opens the browser to the running app. |
| Browser did not open | Open `http://localhost:5173` yourself while the black window is open. |
| An assessment says "running" for a long time | Earth Engine downloads can take 1-2 minutes; the page updates by itself. |

## 2. For the developer: build the installer

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
```

Needs `uv`, Node.js/npm, Inno Setup 6 (`winget install JRSoftware.InnoSetup`) and the git-ignored files
`backend\.env.render`, `frontend\.env.render`, `backend\.gee-key.json` (the same ones used for Render). About
10 minutes. Output: `C:\agrishield-build\dist\AgriShield-Setup-<version>.exe`. The build works in
`C:\agrishield-build` (outside OneDrive) and changes nothing in the repository.

What `build.ps1` does:

1. copies the repo to `C:\agrishield-build\src` without secrets or build leftovers;
2. builds the website with the public `VITE_*` values from `frontend\.env.render`, runs `check:bundle-secrets`;
3. copies a portable CPython 3.12 (the one `uv` manages) and installs the backend packages at the exact versions
   of `uv.lock` (no dev tools, no torch) plus `waitress` from `packaging/windows/requirements-desktop.txt`;
4. adds the Visual C++ runtime DLLs next to `python.exe`;
5. fetches the RF bundle and model reports from the private Supabase bucket (checksums verified);
6. writes `config\agrishield.env` with `backend/scripts/desktop_env.py` and copies the Earth Engine key;
7. removes caches and test suites, then self-checks every import and the settings with a PATH that has no Python,
   Node or uv;
8. compiles `packaging/windows/AgriShield.iss` with Inno Setup.

**Secrets.** The installer contains the Supabase service-role key, the app-role database URL (never the owner
password) and the Earth Engine service-account key. Hand it over privately; never upload it publicly. Rotating any
of these keys means rebuilding the installer.

### Smoke test

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\smoke.ps1
```

Installs the newest installer silently into a temp folder whose path has a space and a non-ASCII letter, starts the
app with a bare PATH, and checks: health, website, deep links, website CSP, all four demo roles offered, five
path-traversal probes cannot read `config\agrishield.env`, reinstalling over an old version leaves no stale files, a second start exits cleanly, uninstall removes the app.
Stop the Vite dev server first (both use port 5173).

## 3. How it works (additive only)

The desktop package adds the files below. The only existing file changed is `backend/agrishield/worker.py`
(a two-line fix, approved by the developer, see "Database session timeout").

| Path | Role |
|---|---|
| `backend/agrishield_desktop/launcher.py` | loads `config\agrishield.env` (paths relative to the install folder), checks port 5173 (IPv4 and IPv6) and the database, builds the unchanged `agrishield.create_app()`, starts the embedded job worker, serves with waitress on `127.0.0.1:5173`, opens the browser |
| `backend/agrishield_desktop/web.py` | blueprint that serves the built website on the same origin as `/api`: SPA fallback to `index.html`, hashed assets cached for a year, a website CSP (the API keeps `default-src 'none'`), API paths keep their JSON 404, `safe_join` blocks traversal to the sibling `config` folder |
| `backend/scripts/desktop_env.py` | writes `config\agrishield.env` from the Render settings: same-origin localhost, `APP_ENV=demo`, a fresh demo-login signing secret per build, no owner credentials |
| `packaging/windows/` | `build.ps1`, `AgriShield.iss`, `smoke.ps1`, `requirements-desktop.txt`, icon |

**Database session timeout.** The app role has `idle_in_transaction_session_timeout = 60s` (doc 07). The job worker
keeps a read transaction open while it downloads scenes from Earth Engine and calls the U-Net Space; from a laptop
that can take more than 60 s, and Supabase then ended the session ("Unexpected processing error"). The desktop
worker now reads the field boundary before it commits the stage change, so no transaction is open during the
download (`tests/test_worker_idle_transaction.py`); this also fixes Render, which shares the same job queue. As a
second safety net the desktop launcher sets the timeout to the job lease length (600 s) on its own sessions.

## 4. Tests

| Test file | What it proves |
|---|---|
| `backend/tests/test_desktop_web.py` | website, deep links, caching, CSP for website vs API, API 404 stays JSON, traversal probes never leak the config, plain `create_app()` unchanged |
| `backend/tests/test_desktop_launcher.py` | config paths with spaces/Unicode, port detection, already-running and busy-port behaviour, no-internet message without traceback, worker started/stopped, desktop sessions get a 10 min idle-in-transaction timeout (PostgreSQL) |
| `backend/tests/test_desktop_env.py` | no owner URL, fresh signing secret, round-trip of values with `#`/backslashes, generated file is a valid demo configuration, CLI prints no secret values |

Run them with waitress available (it is deliberately not in the project environment):

```bash
cd backend
uv run --with waitress==3.0.2 pytest -q
```

Plain `uv run pytest -q` still works; it skips the launcher tests because waitress is missing.
