# Build the AgriShield AI Windows installer: C:\agrishield-build\dist\AgriShield-Setup-<version>.exe
#
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
#
# Needs on THIS (developer) laptop: uv, Node.js/npm, Inno Setup 6, and the git-ignored files
# backend\.env.render, frontend\.env.render, backend\.gee-key.json. The client laptop needs nothing.
# Works outside OneDrive (C:\agrishield-build). Never prints secret values. Changes nothing in the repo.

param(
    [string]$Out = "C:\agrishield-build",
    [string]$PythonVersion = "3.12.14"
)

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$Src = Join-Path $Out "src"
$Stage = Join-Path $Out "staging"
$Dist = Join-Path $Out "dist"
$Runtime = Join-Path $Stage "runtime"

function Step($text) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Green }
function Fail($text) { Write-Host "ERROR: $text" -ForegroundColor Red; exit 1 }
function Run {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { Fail "$Exe failed (exit $LASTEXITCODE)" }
}

# ---- 1. Prerequisites ----------------------------------------------------------------------------------------
Step "Checking build tools and secret files"
foreach ($tool in "uv", "node", "npm") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { Fail "$tool not found on PATH" }
}
$Iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) { Fail "Inno Setup 6 not found. Install it: winget install JRSoftware.InnoSetup" }
$BackendRender = Join-Path $Repo "backend\.env.render"
$FrontendRender = Join-Path $Repo "frontend\.env.render"
$GeeKey = Join-Path $Repo "backend\.gee-key.json"
foreach ($f in $BackendRender, $FrontendRender, $GeeKey) {
    if (-not (Test-Path $f)) { Fail "missing $f (git-ignored secret file, see docs/19_windows_desktop_package.md)" }
}
$Version = (Select-String -Path (Join-Path $Repo "backend\pyproject.toml") -Pattern '^version\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
Write-Host "AgriShield AI version $Version, Python $PythonVersion, Inno Setup: $Iscc"

# ---- 2. Clean copy of the repo outside OneDrive (no secrets, no build leftovers) ------------------------------
Step "Copying the source to $Src"
foreach ($d in $Src, $Stage) { if (Test-Path $d) { Remove-Item -Recurse -Force $d } }
New-Item -ItemType Directory -Force $Src, $Stage, $Dist | Out-Null
robocopy $Repo $Src /E /NFL /NDL /NJH /NJS /NP `
    /XD .git .venv node_modules dist .local __pycache__ .pytest_cache .ruff_cache .superpowers `
    /XF .env .env.local .env.local.* .env.render .env.supabase .env.supabase.* .gee-key.json *.pyc | Out-Null
if ($LASTEXITCODE -ge 8) { Fail "robocopy failed (exit $LASTEXITCODE)" }
$LASTEXITCODE = 0

# ---- 3. Website ----------------------------------------------------------------------------------------------
Step "Building the website (npm ci + vite build)"
Copy-Item $FrontendRender (Join-Path $Src "frontend\.env.production.local")
Push-Location (Join-Path $Src "frontend")
try {
    Run "npm.cmd" @("ci", "--no-audit", "--no-fund")
    Run "npm.cmd" @("run", "build")
    Run "npm.cmd" @("run", "check:bundle-secrets")
} finally { Pop-Location }
Remove-Item (Join-Path $Src "frontend\.env.production.local")
Copy-Item -Recurse (Join-Path $Src "frontend\dist") (Join-Path $Stage "web")

# ---- 4. Portable Python with every backend package -----------------------------------------------------------
Step "Preparing portable Python $PythonVersion"
Run "uv" @("python", "install", $PythonVersion)
$PyExe = (& uv python find $PythonVersion --no-project).Trim()
if (-not (Test-Path $PyExe)) { Fail "uv python find did not return python.exe" }
robocopy (Split-Path $PyExe) $Runtime /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
if ($LASTEXITCODE -ge 8) { Fail "robocopy of Python failed" }
$LASTEXITCODE = 0
$RtPython = Join-Path $Runtime "python.exe"

Step "Installing backend packages (exact versions from uv.lock, no dev tools, no torch)"
$Req = Join-Path $Out "requirements.txt"
Push-Location (Join-Path $Src "backend")
try {
    Run "uv" @("export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-project", "--format", "requirements-txt", "-o", $Req)
} finally { Pop-Location }
$env:UV_LINK_MODE = "copy"
Run "uv" @("pip", "install", "--python", $RtPython, "--break-system-packages", "-r", $Req,
    "-r", (Join-Path $Src "packaging\windows\requirements-desktop.txt"))
Run "uv" @("pip", "install", "--python", $RtPython, "--break-system-packages", "--no-deps", (Join-Path $Src "backend"))
$SitePackages = Join-Path $Runtime "Lib\site-packages"
Copy-Item -Recurse (Join-Path $Src "backend\agrishield_desktop") (Join-Path $SitePackages "agrishield_desktop")

# ---- 5. Microsoft Visual C++ runtime next to python.exe (client may not have it installed) --------------------
Step "Adding the Visual C++ runtime DLLs"
foreach ($dll in "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "vcruntime140.dll", "vcruntime140_1.dll", "concrt140.dll") {
    $from = Join-Path "$env:WINDIR\System32" $dll
    $to = Join-Path $Runtime $dll
    if ((Test-Path $from) -and -not (Test-Path $to)) { Copy-Item $from $to; Write-Host "  + $dll" }
}

# ---- 6. Model files (RF bundle + reports) from the private Supabase bucket, checksums verified ------------------
Step "Fetching model files"
$fetch = @'
import os, subprocess, sys
from dotenv import dotenv_values
env = dict(os.environ)
env.update({k: v for k, v in dotenv_values(sys.argv[1]).items() if k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY") and v})
sys.exit(subprocess.call([sys.executable, sys.argv[2], "fetch", sys.argv[3]], env=env))
'@
$fetchPy = Join-Path $Out "fetch_models.py"
Set-Content -Path $fetchPy -Value $fetch -Encoding ascii
Run $RtPython @("-I", $fetchPy, $BackendRender, (Join-Path $Src "backend\scripts\model_files.py"), (Join-Path $Stage "models"))

# ---- 7. Settings file + Earth Engine key ----------------------------------------------------------------------
Step "Writing config\agrishield.env"
Run $RtPython @("-I", (Join-Path $Src "backend\scripts\desktop_env.py"), $BackendRender, (Join-Path $Stage "config\agrishield.env"))
Copy-Item $GeeKey (Join-Path $Stage "config\gee-key.json")

# ---- 8. Trim -----------------------------------------------------------------------------------------------------
Step "Removing caches and test suites"
Get-ChildItem $Runtime -Recurse -Directory -Force -Filter "__pycache__" | Remove-Item -Recurse -Force
foreach ($d in (Join-Path $Runtime "Lib\test"), (Join-Path $Runtime "Lib\idlelib"), (Join-Path $Runtime "Lib\tkinter"),
               (Join-Path $Runtime "tcl"), (Join-Path $Runtime "include")) {
    if (Test-Path $d) { Remove-Item -Recurse -Force $d }
}
Get-ChildItem $SitePackages -Directory | ForEach-Object {
    Get-ChildItem $_.FullName -Recurse -Directory -Force | Where-Object { $_.Name -eq "tests" } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

# ---- 9. Self-check with a PATH that has no Python, Node or uv ------------------------------------------------
Step "Self-check (imports + settings) with a bare PATH"
$check = @'
import os, sys
from pathlib import Path
import agrishield, agrishield_desktop.launcher as launcher
import rasterio, geopandas, pyogrio, shapely, cv2, sklearn, ee, reportlab, psycopg, waitress, numpy, joblib
home = Path(sys.argv[1])
launcher.load_desktop_env(home)
from agrishield.config import load_settings
s = load_settings()
assert s.app_env == "demo" and s.allows_dev_login and s.imagery_provider == "earthengine", "settings"
for key in launcher.PATH_KEYS:
    assert Path(os.environ[key]).exists(), key + " file missing"
from agrishield import create_app
app = create_app()
launcher.register_web(app, Path(os.environ["WEB_DIST_DIR"]))
print("self-check OK:", len(list(app.url_map.iter_rules())), "routes")
'@
$checkPy = Join-Path $Out "self_check.py"
Set-Content -Path $checkPy -Value $check -Encoding ascii
$savedPath = $env:PATH
$env:PATH = "$env:WINDIR\System32;$env:WINDIR"
try { Run $RtPython @("-I", $checkPy, $Stage) } finally { $env:PATH = $savedPath }
Remove-Item $checkPy, $fetchPy, $Req

# ---- 10. Installer -------------------------------------------------------------------------------------------
Step "Compiling the installer"
$Iss = Join-Path $Src "packaging\windows\AgriShield.iss"
Run $Iscc @("/Q", "/DAppVersion=$Version", "/DStage=$Stage", "/DOutDir=$Dist", $Iss)
$Setup = Join-Path $Dist "AgriShield-Setup-$Version.exe"
$sizeMb = [math]::Round((Get-Item $Setup).Length / 1MB, 1)
$stageMb = [math]::Round(((Get-ChildItem $Stage -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB, 0)
Write-Host ""
Write-Host "DONE: $Setup ($sizeMb MB; installs about $stageMb MB)" -ForegroundColor Green
Write-Host "Give this file to the client privately (it contains the demo keys). Never upload it publicly."
