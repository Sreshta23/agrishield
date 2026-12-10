# Smoke test for the built installer: silent per-user install into a temp folder whose path has a space and a
# non-ASCII letter, start the app with a PATH that has no Python/Node/uv, check it over HTTP, then uninstall.
#
#   powershell -ExecutionPolicy Bypass -File packaging\windows\smoke.ps1 [-Setup <path to AgriShield-Setup-*.exe>]
#
# Port 5173 must be free (stop the Vite dev server first). Uses the real Supabase database (read-only checks).

param([string]$Setup = "")

$ErrorActionPreference = "Stop"
if (-not $Setup) {
    $Setup = (Get-ChildItem "C:\agrishield-build\dist\AgriShield-Setup-*.exe" | Sort-Object LastWriteTime | Select-Object -Last 1).FullName
}
if (-not $Setup -or -not (Test-Path $Setup)) { Write-Host "No installer found"; exit 1 }

$Tmp = Join-Path $env:LOCALAPPDATA "Temp"  # long path; $env:TEMP may be an 8.3 short name
$Dir = Join-Path $Tmp ("AgriShield Smoke " + [char]0x00DC)
$Base = "http://localhost:5173"
$Curl = "$env:WINDIR\System32\curl.exe"
$results = New-Object System.Collections.Generic.List[string]
$failed = 0

function Check($name, [bool]$ok) {
    $script:results.Add(("{0}  {1}" -f ($(if ($ok) { "PASS" } else { "FAIL" }), $name)))
    if (-not $ok) { $script:failed++ }
}
function Get-Body($path) { (& $Curl -s --path-as-is --max-time 30 "$Base$path") -join "`n" }
function Get-Headers($path) { & $Curl -s -o NUL -D - --path-as-is --max-time 30 "$Base$path" }

if (Test-Path -LiteralPath (Join-Path $Dir "unins000.exe")) {
    Start-Process (Join-Path $Dir "unins000.exe") -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait
    Start-Sleep -Seconds 3
}
if (Test-Path -LiteralPath $Dir) { Remove-Item -LiteralPath $Dir -Recurse -Force }
Write-Host "Installing $Setup into $Dir"
$p = Start-Process $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
    "/MERGETASKS=!desktopicon", "/DIR=`"$Dir`"" -Wait -PassThru
Check "installer exit code 0" ($p.ExitCode -eq 0)
Check "python.exe installed" (Test-Path (Join-Path $Dir "runtime\python.exe"))

# Upgrade over an existing install: files of the old version (e.g. a removed package) must not survive.
$stale = Join-Path $Dir "runtime\Lib\site-packages\stale_old_package"
New-Item -ItemType Directory -Force $stale | Out-Null
Set-Content (Join-Path $stale "__init__.py") "raise ImportError('old version')"
$p2 = Start-Process $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/MERGETASKS=!desktopicon", "/DIR=`"$Dir`"" -Wait -PassThru
Check "reinstall over an existing install removes old runtime files" ($p2.ExitCode -eq 0 -and -not (Test-Path $stale) -and (Test-Path (Join-Path $Dir "runtime\python.exe")))

$savedPath = $env:PATH
$env:PATH = "$env:WINDIR\System32;$env:WINDIR"
$env:AGRISHIELD_NO_BROWSER = "1"
$log = Join-Path $Tmp "agrishield-smoke-out.txt"
$err = Join-Path $Tmp "agrishield-smoke-err.txt"
try {
    $app = Start-Process (Join-Path $Dir "runtime\python.exe") -ArgumentList "-I", "-m", "agrishield_desktop" `
        -WorkingDirectory $Dir -PassThru -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err
} finally { $env:PATH = $savedPath }

try {
    $up = $false
    for ($i = 0; $i -lt 90; $i++) {
        Start-Sleep -Seconds 1
        if ($app.HasExited) { break }
        if ((Get-Body "/healthz") -match '"status"\s*:\s*"ok"') { $up = $true; break }
    }
    Check "app answers /healthz (bare PATH, path with space + non-ASCII)" $up
    if ($up) {
        Check "/ serves the website" ((Get-Body "/") -match "<title>AgriShield AI</title>")
        Check "/claims/x deep link serves the website" ((Get-Body "/claims/x") -match "<div id=`"root`">")
        $h = (Get-Headers "/") -join "`n"
        Check "website CSP allows own scripts" ($h -match "script-src 'self'")
        $users = (Get-Body "/api/v1/dev/users") | ConvertFrom-Json
        $roles = @($users.items | ForEach-Object { $_.roles } | Sort-Object -Unique)
        foreach ($r in "admin", "analyst", "reviewer", "farmer") { Check "demo login offers role $r" ($roles -contains $r) }
        foreach ($t in "/..%2fconfig%2fagrishield.env", "/%2e%2e/config/agrishield.env", "/../config/agrishield.env",
                       "/assets/..%2f..%2fconfig%2fagrishield.env", "/..%5cconfig%5cagrishield.env") {
            Check "no secrets via $t" (-not ((Get-Body $t) -match "SUPABASE|DATABASE_URL"))
        }
        $env:AGRISHIELD_NO_BROWSER = "1"
        $second = Start-Process (Join-Path $Dir "runtime\python.exe") -ArgumentList "-I", "-m", "agrishield_desktop" `
            -WorkingDirectory $Dir -PassThru -WindowStyle Hidden -Wait
        Check "second start detects the running app and exits 0" ($second.ExitCode -eq 0)
    }
} finally {
    if (-not $app.HasExited) { Stop-Process -Id $app.Id -Force }
    Remove-Item Env:\AGRISHIELD_NO_BROWSER -ErrorAction SilentlyContinue
}

$un = Join-Path $Dir "unins000.exe"
if (Test-Path $un) {
    $u = Start-Process $un -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait -PassThru
    Start-Sleep -Seconds 3
    Check "uninstaller removes the app" ($u.ExitCode -eq 0 -and -not (Test-Path (Join-Path $Dir "runtime")))
}

Write-Host ""
$results | ForEach-Object { Write-Host $_ }
if ($failed -gt 0) {
    Write-Host "`n$failed check(s) FAILED. App output:"; Get-Content $log, $err -ErrorAction SilentlyContinue | Select-Object -Last 40
    exit 1
}
Write-Host "`nAll smoke checks passed."
