# Windows desktop package

Builds `C:\agrishield-build\dist\AgriShield-Setup-<version>.exe`: a per-user installer that runs AgriShield AI on a
Windows 10/11 laptop with **no Python, Node.js or anything else installed**. The app opens at
`http://localhost:5173` and uses the same Supabase database, Earth Engine account and U-Net Space as the Render demo,
so the laptop needs internet. Full guide: `docs/19_windows_desktop_package.md`.

## Build (developer laptop)

```powershell
powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
```

Needs `uv`, Node.js/npm, Inno Setup 6 (`winget install JRSoftware.InnoSetup`) and the git-ignored files
`backend\.env.render`, `frontend\.env.render`, `backend\.gee-key.json`. About 10 minutes.

| File | Purpose |
|---|---|
| `build.ps1` | copies the repo to `C:\agrishield-build\src`, builds the website, prepares portable Python with the locked packages, fetches the model files, writes `config\agrishield.env`, self-checks with a bare PATH, compiles the installer |
| `AgriShield.iss` | Inno Setup script: per-user install, desktop + Start menu shortcut, uninstaller |
| `requirements-desktop.txt` | `waitress` (Windows web server), installed only into the package runtime |
| `make_icon.py` / `AgriShield.ico` | icon drawn from `frontend/public/favicon.svg` |
| `smoke.ps1` | installs the built setup silently into a temp folder and checks the running app |

The installer contains the demo keys (Supabase service role, app-role database URL, Earth Engine service account).
Hand it to the client privately; never upload it publicly.
