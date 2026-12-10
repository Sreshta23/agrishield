# Windows Desktop Package Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship `AgriShield-Setup-<version>.exe` so the client's Windows laptop (no Python, no Node) runs the full app at `http://localhost:5173` from a desktop icon, with every feature of today's localhost and the four demo roles.

**Architecture:** **Additive only — no existing file is edited.** A new package `backend/agrishield_desktop/` (outside the `agrishield` package) builds the normal app with the unchanged `agrishield.create_app()` and attaches a blueprint that serves the built React site (same origin, so `/api` needs no CORS). Its launcher loads a config file from the install folder, checks the database, starts the embedded job worker and serves the app with waitress on 127.0.0.1:5173, then opens the browser. A PowerShell build script assembles a portable CPython 3.12 with all packages pre-installed, the built website, RF model files and the Earth Engine key, and Inno Setup turns that folder into a per-user installer.

**Tech Stack:** Flask, waitress, python-build-standalone CPython 3.12 (via uv), Vite/React build, Inno Setup 6, PowerShell 5.1.

**Spec:** `docs/superpowers/specs/2026-12-10-windows-desktop-package-design.md`

## Global Constraints

- **Developer rule (2026-12-10): old code must not change, and the developer's laptop must keep running the normal servers (`start-agrishield.bat`, `flask run`, `npm run dev`) exactly as today.** Only NEW files are added. No edit to any existing file: not `agrishield/**`, `pyproject.toml`, `uv.lock`, `frontend/**`, `render.yaml`, `.gitignore`, existing docs or tests. Work happens on branch `desktop-package` (pushing to `main` could trigger a Render deploy); merging is the developer's decision.
- Proof at the end: `git diff --name-status main...desktop-package` shows only `A` (added) lines, and the full existing test suite gives the same result as the baseline taken in Task 0.
- `waitress` is not added to `pyproject.toml`; it is pinned in the new file `packaging/windows/requirements-desktop.txt` (`waitress==3.0.2`) and installed only into the portable runtime and, for tests, with `uv run --with waitress==3.0.2` (does not change `.venv` or `uv.lock`).
- Build outputs live in `C:\agrishield-build\` (outside the repo), so `.gitignore` needs no change.
- On the developer's laptop, the desktop app and the Vite dev server both want port 5173: run one at a time (the launcher detects a busy port and says so).

- Client installs nothing except the installer; Windows 10/11 64-bit + internet + browser. No admin rights (`PrivilegesRequired=lowest`, install to `{localappdata}\Programs\AgriShield AI`).
- Serve on `127.0.0.1:5173`, open `http://localhost:5173` (already in the Supabase Auth redirect allowlist).
- `APP_ENV=demo`, `RUN_EMBEDDED_WORKER` behaviour via the launcher, `AUTH_DEV_LOGIN_ENABLED=true` with a fresh ≥32-char `AUTH_DEV_SIGNING_SECRET` per build, `IMAGERY_PROVIDER=earthengine` with `GEE_SERVICE_ACCOUNT_KEY` (never the personal token), U-Net via `ML_PREVIEW_REMOTE_URL` + `ML_PREVIEW_REPORT` (no torch), RF via `RF_SEVERITY_MODEL/REPORT`, `STORAGE_BACKEND=supabase`.
- Ship only the app-role `DATABASE_URL` from `backend/.env.render`; never `MIGRATION_DATABASE_URL` / the owner password. The client app never runs migrations.
- Secrets never go into `VITE_*`, Git, logs or console output. `npm run check:bundle-secrets` must pass.
- Python `>=3.12,<3.13`; backend deps exactly as `uv.lock`; no dev deps, no torch in the package.
- Build in `C:\agrishield-build` (outside OneDrive).
- Repo rules from `agrishield-ai/AGENTS.md` apply to the new files (ruff, tests, no secrets).

## Review Focus

1. **Path traversal on the static route** (`/..%2fconfig%2fagrishield.env`, `/%2e%2e/config/gee-key.json`): the secrets folder sits next to `web\`; must return 404 or index.html, never the file. Test in Task 1.
2. **Second double-click while the app is already running** (port 5173 taken by AgriShield): open the browser to the running app and exit 0, not a crash; port taken by something else → clear message. Test in Task 2.
3. **No internet / Supabase unreachable at start:** launcher prints a plain message ("Internet connection or database not reachable") and keeps the window open, no traceback wall. Test in Task 2.
4. **Install path with spaces and non-ASCII user names** (`C:\Users\Rāju\AppData\Local\Programs\AgriShield AI`): relative paths in the config resolve correctly. Test in Task 2.
5. **Browser refresh on a deep link** (`/claims/<id>`) returns the app, while an unknown `/api/v1/...` path still returns the API's JSON 404. Test in Task 1.

---

### Task 0: Branch and baseline

- [ ] **Step 1:** `git switch -c desktop-package` (from the current `main`; the untracked screenshot stays untracked).
- [ ] **Step 2: Baseline** — `cd backend; uv run pytest -q` and `cd frontend; npm test` → record the counts (expected 231 passed / 2 skipped, 23 passed). Later tasks must match these numbers for the old tests.

---

### Task 1: Website blueprint (new file, attached by the desktop app only)

**Files:**
- Create: `backend/agrishield_desktop/__init__.py` (empty docstring), `backend/agrishield_desktop/web.py`
- Test: `backend/tests/test_desktop_web.py`

**Interfaces:**
- Produces: `register_web(app: Flask, dist_dir: Path) -> None` (raises `ValueError("web folder must contain index.html")` if `dist_dir/index.html` is missing); constant `WEB_CSP: str`.
- The app comes from the unchanged `agrishield.create_app(settings)`; nothing in `agrishield/` knows about the website.

- [ ] **Step 1: Write the failing tests** (build a tmp dist: `index.html` containing `AgriShield AI`, `assets/app-abc.js`, `favicon.svg`; a sibling `config/agrishield.env` with `SECRET=leak`; settings via a `base_settings`-style env with `WEB_DIST_DIR=<tmp>/web` and a dummy `DATABASE_URL`; no DB needed. Define fixtures `web_client` and `app_without_web` in this file — conftest's `client` needs Postgres)

```python
def test_root_serves_index(web_client): r = web_client.get("/"); assert r.status_code == 200 and b"AgriShield AI" in r.data
def test_deep_link_serves_index(web_client): assert b"AgriShield AI" in web_client.get("/claims/123").data
def test_asset_served_with_long_cache(web_client):
    r = web_client.get("/assets/app-abc.js"); assert r.status_code == 200
    assert "immutable" in r.headers["Cache-Control"]
def test_index_not_cached(web_client): assert web_client.get("/").headers["Cache-Control"] == "no-cache"
def test_unknown_api_path_stays_json_404(web_client):
    r = web_client.get("/api/v1/does-not-exist"); assert r.status_code == 404 and r.is_json
def test_healthz_still_api(web_client): assert web_client.get("/healthz").get_json() == {"status": "ok"}
@pytest.mark.parametrize("p", ["/..%2fconfig%2fagrishield.env", "/%2e%2e/config/agrishield.env",
                               "/assets/..%2f..%2fconfig%2fagrishield.env", "/../config/agrishield.env"])
def test_traversal_never_leaks(web_client, p): assert b"leak" not in web_client.get(p).data
def test_html_csp_allows_app(web_client):
    csp = web_client.get("/").headers["Content-Security-Policy"]
    for part in ["script-src 'self'", "connect-src 'self' https://*.supabase.co",
                 "img-src 'self' data: blob: https:", "frame-ancestors 'none'"]: assert part in csp
def test_api_csp_unchanged(web_client):
    assert web_client.get("/healthz").headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
def test_plain_app_unchanged(app_without_web): assert app_without_web.test_client().get("/").status_code == 404
def test_missing_index_is_error(tmp_path, app_without_web):
    with pytest.raises(ValueError, match="index.html"): register_web(app_without_web, tmp_path)
```

- [ ] **Step 2: Run to verify they fail**

Run: `cd backend; uv run pytest tests/test_desktop_web.py -q`
Expected: FAIL (`agrishield_desktop` missing).

- [ ] **Step 3: Implement** (fixtures: `app_without_web = create_app(load_settings(env))` with a dummy `DATABASE_URL`; `web_client` = same app after `register_web`)
  - `agrishield_desktop/web.py`: blueprint `web` with routes `/` and `/<path:path>`. Paths starting with `api/` or equal to `healthz` → `abort(404)` (so the API error handler answers JSON). Existing file → `send_from_directory(dist_dir, path)` (Werkzeug `safe_join` rejects traversal); otherwise `index.html`. `assets/*` → `Cache-Control: public, max-age=31536000, immutable`; everything else → `no-cache`. Set `Content-Security-Policy` to `WEB_CSP` in the blueprint's own `after_request` (Flask runs blueprint hooks before the app's, and the app only uses `setdefault`, so `observability.py` stays untouched):
    `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self' https://*.supabase.co; worker-src 'self' blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'`
- [ ] **Step 4: Run tests** — `uv run pytest tests/test_desktop_web.py -q` → PASS; `uv run pytest -q` → old tests same as the Task 0 baseline, plus the new ones.

- [ ] **Step 5: Commit** — `git add backend/agrishield_desktop backend/tests/test_desktop_web.py; git commit -m "Desktop: blueprint that serves the built website"`

---

### Task 2: Desktop launcher

**Files:**
- Create: `backend/agrishield_desktop/launcher.py`, `backend/agrishield_desktop/__main__.py` (`raise SystemExit(main())`), `packaging/windows/requirements-desktop.txt` (`waitress==3.0.2`)
- Test: `backend/tests/test_desktop_launcher.py` (run with `uv run --with waitress==3.0.2 pytest ...`)

**Interfaces:**
- Consumes: unchanged `agrishield.create_app`, `agrishield.config.load_settings`, `agrishield.embedded_worker.start/stop`; `register_web` (Task 1). `WEB_DIST_DIR` is read by the launcher itself from the env, not by `Settings`.
- Produces (used by Task 3/4): `HOST = "127.0.0.1"`, `PORT = 5173`, `URL = "http://localhost:5173"`, `CONFIG_RELPATH = Path("config/agrishield.env")`, `PATH_KEYS = ("GEE_SERVICE_ACCOUNT_KEY", "RF_SEVERITY_MODEL", "RF_SEVERITY_REPORT", "ML_PREVIEW_REPORT", "WEB_DIST_DIR")`,
  `install_dir() -> Path` (env `AGRISHIELD_HOME`, else the folder above `sys.executable`'s `runtime\`),
  `load_desktop_env(home: Path) -> dict[str, str]` (reads the file with `dotenv_values`, makes `PATH_KEYS` absolute against `home`, writes into `os.environ` with override),
  `port_state(host: str, port: int) -> Literal["free", "agrishield", "other"]` (`agrishield` when `GET http://localhost:5173/healthz` returns `{"status":"ok"}` within 2 s),
  `check_database(app: Flask) -> None` (`SELECT 1`; raises `StartupError` with a plain message),
  `class StartupError(Exception)`, `main(argv: list[str] | None = None) -> int`. Env `AGRISHIELD_NO_BROWSER=1` skips opening the browser (smoke test).

- [ ] **Step 1: Write the failing tests**

```python
def test_paths_resolved_against_home_with_spaces_and_unicode(tmp_path):
    home = tmp_path / "Rāju" / "AgriShield AI"; (home / "config").mkdir(parents=True)
    (home / "config" / "agrishield.env").write_text("GEE_SERVICE_ACCOUNT_KEY=config\\gee-key.json\nWEB_DIST_DIR=web\nAPP_ENV=demo\n", encoding="utf-8")
    env = launcher.load_desktop_env(home)
    assert Path(env["GEE_SERVICE_ACCOUNT_KEY"]) == home / "config" / "gee-key.json"
    assert Path(env["WEB_DIST_DIR"]) == home / "web" and env["APP_ENV"] == "demo"
def test_missing_config_is_startup_error(tmp_path):
    with pytest.raises(launcher.StartupError, match="config"): launcher.load_desktop_env(tmp_path)
def test_port_free(): assert launcher.port_state("127.0.0.1", free_port()) == "free"
def test_port_taken_by_agrishield(requests_mock, busy_port): requests_mock.get(..., json={"status": "ok"}); assert ... == "agrishield"
def test_port_taken_by_other(requests_mock, busy_port): requests_mock.get(..., status_code=404); assert ... == "other"
def test_main_opens_running_app_and_exits_0(monkeypatch): # port_state -> "agrishield"; webbrowser.open called with URL; serve not called; returns 0
def test_main_other_port_owner_returns_1_with_message(monkeypatch, capsys): # "other" -> 1, "5173" in output
def test_main_db_unreachable_message(monkeypatch, capsys): # check_database raises StartupError -> 1; "Internet" in output; no "Traceback"
def test_main_serves_and_starts_worker(monkeypatch): # waitress.serve patched; embedded_worker.start called once; serve(host="127.0.0.1", port=5173, threads=8)
```
`main` waits for Enter on error only when `sys.stdin.isatty()` (tests are not a TTY).

- [ ] **Step 2: Run to verify they fail** — `uv run --with waitress==3.0.2 pytest tests/test_desktop_launcher.py -q` → FAIL (module missing).

- [ ] **Step 3: Implement `agrishield_desktop/launcher.py`** with the interfaces above. `main`: title the console `AgriShield AI - close this window to stop` (`os.system("title ...")` on Windows), print short plain-English status lines, order: `load_desktop_env` → `port_state` → `create_app()` (unchanged factory) → `register_web(app, Path(os.environ["WEB_DIST_DIR"]))` → `check_database` → `embedded_worker.start(app)` → `threading.Timer(2, webbrowser.open, [URL])` unless `AGRISHIELD_NO_BROWSER` → `waitress.serve(app, host=HOST, port=PORT, threads=8)`; `finally: embedded_worker.stop(handle)`. `StartupError` messages: config missing, port busy, "Internet connection or database not reachable - check the internet and start AgriShield again". Never print env values.

- [ ] **Step 4: Run tests** — new file PASS; `uv run pytest -q` all pass; `uv run ruff check .` clean.

- [ ] **Step 5: Commit** — `git commit -m "Desktop launcher: one process serves API, worker and website on localhost:5173"` (launcher.py, __main__.py, requirements-desktop.txt, test).

---

### Task 3: Desktop config generator

**Files:**
- Create: `backend/scripts/desktop_env.py`
- Test: `backend/tests/test_desktop_env.py` (import like `test_unit_model_files.py` via `importlib.util.spec_from_file_location`)

**Interfaces:**
- Consumes: `launcher.PATH_KEYS`, `launcher.URL` (Task 2).
- Produces: `build_env(render_env: dict[str, str]) -> dict[str, str]`; `write_env(values: dict[str, str], dest: Path) -> None`; CLI `python scripts/desktop_env.py <render_env_file> <dest_file>` (prints only key names).

`build_env` copies from `.env.render`: `DATABASE_URL, SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, AUTH_JWT_ISSUER, AUTH_JWKS_URL, GEE_PROJECT, ML_PREVIEW_REMOTE_URL` (missing one → `SystemExit` naming the key). Fixed values: `APP_ENV=demo, LOG_LEVEL=INFO, AUTH_DEV_LOGIN_ENABLED=true, AUTH_DEV_SIGNING_SECRET=secrets.token_urlsafe(48), STORAGE_BACKEND=supabase, IMAGERY_PROVIDER=earthengine, GEE_SERVICE_ACCOUNT_KEY=config/gee-key.json, RF_SEVERITY_MODEL=models/rf-v1/rf_severity.joblib, RF_SEVERITY_REPORT=models/rf-v1/evaluation_report.json, ML_PREVIEW_REPORT=models/unet-ssl4eo-v1/evaluation_report.json, WEB_DIST_DIR=web, PUBLIC_API_BASE_URL=http://localhost:5173, CORS_ALLOWED_ORIGINS=http://localhost:5173, TRUSTED_PROXY_COUNT=0`, DB pool values from `render.yaml` (`DB_POOLER_MODE=session, DB_POOL_PRE_PING=false, DB_POOL_RECYCLE_SECONDS=240, DB_POOL_IDLE_PING_SECONDS=30, DB_POOL_SIZE=5, DB_MAX_OVERFLOW=10, DB_POOL_TIMEOUT_SECONDS=15`). Never `MIGRATION_DATABASE_URL`, never `RUN_EMBEDDED_WORKER` (launcher starts the worker itself).

- [ ] **Step 1: Failing tests**

```python
RENDER = {"DATABASE_URL": "postgresql://agrishield_api.ref:pw@pooler.example:5432/postgres?sslmode=require", "SUPABASE_URL": "https://ref.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "srv", "AUTH_JWT_ISSUER": "https://ref.supabase.co/auth/v1", "AUTH_JWKS_URL": "https://ref.supabase.co/auth/v1/.well-known/jwks.json", "GEE_PROJECT": "p", "ML_PREVIEW_REMOTE_URL": "https://x.hf.space", "MIGRATION_DATABASE_URL": "postgresql://postgres:owner@h/db", "CORS_ALLOWED_ORIGINS": "https://agrishield-795i.onrender.com"}
def test_no_owner_url(): assert "MIGRATION_DATABASE_URL" not in desktop_env.build_env(RENDER)
def test_local_origin(): e = desktop_env.build_env(RENDER); assert e["CORS_ALLOWED_ORIGINS"] == e["PUBLIC_API_BASE_URL"] == "http://localhost:5173"
def test_fresh_signing_secret(): assert desktop_env.build_env(RENDER)["AUTH_DEV_SIGNING_SECRET"] != desktop_env.build_env(RENDER)["AUTH_DEV_SIGNING_SECRET"]
def test_missing_key_fails(): with pytest.raises(SystemExit, match="GEE_PROJECT"): desktop_env.build_env({k: v for k, v in RENDER.items() if k != "GEE_PROJECT"})
def test_output_is_a_valid_demo_config(tmp_path):
    # write file + fake web/index.html, config/gee-key.json, model files; load_desktop_env(home) then load_settings()
    s = load_settings(dict(os.environ)); assert s.app_env == "demo" and s.allows_dev_login and s.allows_experimental_models
    assert s.imagery_provider == "earthengine" and s.web_dist_dir.endswith("web")
def test_cli_never_prints_values(tmp_path, capsys): # run main; "srv" and "pw" not in captured output
```

- [ ] **Step 2: Run** — FAIL (script missing).
- [ ] **Step 3: Implement** `build_env`, `write_env` (`KEY=value` lines, UTF-8, LF), CLI.
- [ ] **Step 4: Run** — PASS; full `uv run pytest -q` passes; ruff clean.
- [ ] **Step 5: Commit** — `git commit -m "Desktop config generator from the Render settings (no owner credentials)"`

---

### Task 4: Build script and installer

**Files:**
- Create: `packaging/windows/build.ps1`, `packaging/windows/AgriShield.iss`, `packaging/windows/AgriShield.ico` (from `frontend/public/favicon.svg`, 16–256 px), `packaging/windows/README.md` (how to build)

**Interfaces:**
- Consumes: Task 2 package `agrishield_desktop`, Task 3 CLI, `backend/scripts/model_files.py fetch <dest>`.
- Produces: `packaging\windows\dist\AgriShield-Setup-<version>.exe`; staging layout exactly as spec §5.1 (`runtime\`, `web\`, `models\`, `config\`); shortcut target `{app}\runtime\python.exe`, parameters `-I -m agrishield_desktop`, working dir `{app}`, icon `AgriShield.ico`, name "AgriShield AI" (desktop + Start menu); uninstaller.

`build.ps1` steps (stop on first error, `$ErrorActionPreference='Stop'`, never echo secret values):
1. Prereq check: `uv`, `node`, `npm`, Inno Setup `ISCC.exe` (`C:\Program Files (x86)\Inno Setup 6\ISCC.exe`; if missing print `winget install JRSoftware.InnoSetup` and exit). `backend\.env.render`, `frontend\.env.render`, `backend\.gee-key.json` present.
2. `robocopy` repo (excluding `.venv`, `node_modules`, `dist`, `.local`, `__pycache__`) to `C:\agrishield-build\src`.
3. Frontend: copy `frontend\.env.render` to `.env.production.local`, `npm ci`, `npm run build`, `npm run check:bundle-secrets`; copy `dist` → `staging\web`.
4. Runtime: `uv python install 3.12.8`; copy the folder of `uv python find 3.12.8` → `staging\runtime`; `uv export --frozen --no-dev --no-hashes --extra desktop --no-emit-project -o req.txt`; `uv pip install --python staging\runtime\python.exe --break-system-packages -r req.txt`; `uv pip install --python ... --break-system-packages --no-deps .\backend`.
5. VC++ runtime app-local: copy `msvcp140.dll, msvcp140_1.dll, msvcp140_2.dll, vcruntime140.dll, vcruntime140_1.dll, concrt140.dll` from `C:\Windows\System32` into `staging\runtime\` (skip ones already there).
6. Models: env from `backend\.env.render` (SUPABASE_URL/SERVICE_ROLE_KEY in-process only) → `staging\runtime\python.exe backend\scripts\model_files.py fetch staging\models` (checksums verified).
7. Config: `python backend\scripts\desktop_env.py backend\.env.render staging\config\agrishield.env`; copy `backend\.gee-key.json` → `staging\config\gee-key.json`.
8. Clean: delete `__pycache__`, `*/tests/`, `pip`/`ensurepip` caches in `staging\runtime`.
9. Self-check: `staging\runtime\python.exe -I -c "import agrishield_desktop, rasterio, geopandas, cv2, sklearn, ee, reportlab, waitress"` must succeed.
10. `ISCC.exe /DAppVersion=<pyproject version> AgriShield.iss` → `dist\AgriShield-Setup-<version>.exe`; print its size.

- [ ] **Step 1:** Install Inno Setup on the dev laptop if missing (`winget install JRSoftware.InnoSetup`) — dev machine only.
- [ ] **Step 2:** Write `build.ps1`, `AgriShield.iss` (`PrivilegesRequired=lowest`, `DefaultDirName={localappdata}\Programs\AgriShield AI`, `ArchitecturesAllowed=x64compatible`, `MinVersion=10.0`, `Compression=lzma2/ultra64`, `SolidCompression=yes`, `[Files]` staging recursive, `[Icons]` desktop + Start menu, `[UninstallDelete]` `{app}\runtime\**\__pycache__`), icon, README.
- [ ] **Step 3: Run the build** — `powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1`
  Expected: self-check prints no error; `dist\AgriShield-Setup-0.1.0.exe` exists, roughly 150–300 MB compressed.
- [ ] **Step 4: Verify secrets did not leak** — `git status` shows no staging/config files; the installer is not in Git; build log has no value from `.env.render` (search the log for the Supabase host and key prefix → none).
- [ ] **Step 5: Commit** — `git add packaging/windows; git commit -m "Windows installer build: portable Python, built website, models, Inno Setup"`

---

### Task 5: Clean-machine smoke test and four-role walkthrough

**Files:**
- Create: `packaging/windows/smoke.ps1`

**Interfaces:**
- Consumes: the installer (Task 4), `AGRISHIELD_NO_BROWSER=1` (Task 2).

`smoke.ps1`: silent install `AgriShield-Setup-*.exe /VERYSILENT /CURRENTUSER /DIR="$env:TEMP\AgriShield Smoke Ü"` (path with space + non-ASCII); start `runtime\python.exe -I -m agrishield_desktop` with `PATH=C:\Windows\System32;C:\Windows` only and `AGRISHIELD_NO_BROWSER=1`; poll `http://localhost:5173/healthz` up to 60 s; assert: `/` contains `AgriShield AI`; `/claims/x` returns HTML; `GET /api/v1/dev/users` lists users whose roles cover `admin, analyst, reviewer, farmer`; `/..%2fconfig%2fagrishield.env` does not contain `SUPABASE`; second launch of the launcher exits 0 (already running). Stop the process, run the uninstaller silently, print PASS/FAIL per check.

- [ ] **Step 1:** Stop any dev server on 5173 (`start-agrishield.bat` windows), write `smoke.ps1`, run it. Expected: every check PASS.
- [ ] **Step 2: Browser walkthrough** (Claude in Chrome, installed app, normal launch via the desktop shortcut): for each demo role — Farmer: create field + claim with claimed area/level; Analyst: run live Earth Engine assessment, check NDVI/NDWI/NDMI, burn (dNBR), SAR flood, damage-zone outlines, RF severity box, U-Net preview layer, claim verification risk; Reviewer: accept evidence, decide claim with reason, generate PDF report, verify integrity; Admin: users/roles page. Any missing layer = FAIL (spec anti-goal). Record a GIF `agrishield_desktop_demo.gif`.
- [ ] **Step 3: Second-laptop check** (developer or client laptop without Python/Node/VC++ installed): install, double-click icon, login as one role, run one assessment. This is the only proof the app-local VC++ DLLs suffice — ask the developer to run it and report.
- [ ] **Step 4: Commit** — `git add packaging/windows/smoke.ps1; git commit -m "Smoke test for the installed desktop app"`

---

### Task 6: Client guide, docs and full checks

**Files:**
- Create: `docs/19_windows_desktop_package.md` (build steps for the developer + client guide: install, SmartScreen "More info → Run anyway", desktop icon, demo roles, close window to stop, "needs internet", troubleshooting: port busy, no internet)
- No existing doc is edited (developer rule). `docs/19` also lists the new tests and how to run them.

- [ ] **Step 1:** Write/update the docs above.
- [ ] **Step 2: Run the checks from `docs/16_testing.md`:** `uv run --with waitress==3.0.2 pytest -q`, `uv run ruff check .`, `uv run bandit -c pyproject.toml -r agrishield agrishield_desktop`, `uv run pip-audit`, `python ../scripts/check_no_mysql.py`, OpenAPI export has no drift (routes outside `/api` must not change `docs/openapi.json`), frontend `npm run typecheck`, `npm test`, `npm run build`, `npm run check:bundle-secrets`, `npm audit`. Expected: all pass; report actual counts.
- [ ] **Step 3: Prove old code is untouched** — `git diff --name-status main...desktop-package` → every line starts with `A`; old test counts equal the Task 0 baseline; `start-agrishield.bat` still starts API (5000), worker and Vite (5173) and a demo login works there (desktop app stopped first).
- [ ] **Step 4: Commit** — `git commit -m "Docs: Windows desktop package build and client guide"`. Do not merge or push to `main`; the developer decides.
