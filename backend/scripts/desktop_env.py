"""Write the Windows desktop package's settings file (config/agrishield.env) from backend/.env.render.

python scripts/desktop_env.py <render_env_file> <dest_file>

Copies only what the app needs at run time from the Render settings (app-role database URL, Supabase, Auth,
Earth Engine project, U-Net Space URL) and sets the desktop values: APP_ENV=demo with the one-click demo roles,
same-origin http://localhost:5173, files relative to the install folder. Never copies the owner/migration
credentials. Prints key names only, never values. Used by packaging/windows/build.ps1.
"""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

from dotenv import dotenv_values

LOCAL_URL = "http://localhost:5173"  # agrishield_desktop.launcher.URL (not imported: it needs waitress)

COPIED = (
    "DATABASE_URL",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
    "AUTH_JWT_ISSUER",
    "AUTH_JWKS_URL",
    "GEE_PROJECT",
    "ML_PREVIEW_REMOTE_URL",
)

FIXED = {
    "APP_ENV": "demo",
    "LOG_LEVEL": "INFO",
    "AUTH_DEV_LOGIN_ENABLED": "true",
    "STORAGE_BACKEND": "supabase",
    "IMAGERY_PROVIDER": "earthengine",
    "GEE_SERVICE_ACCOUNT_KEY": "config/gee-key.json",
    "RF_SEVERITY_MODEL": "models/rf-v1/rf_severity.joblib",
    "RF_SEVERITY_REPORT": "models/rf-v1/evaluation_report.json",
    "ML_PREVIEW_REPORT": "models/unet-ssl4eo-v1/evaluation_report.json",
    "WEB_DIST_DIR": "web",
    "PUBLIC_API_BASE_URL": LOCAL_URL,
    "CORS_ALLOWED_ORIGINS": LOCAL_URL,
    "TRUSTED_PROXY_COUNT": "0",
    # Same pool settings as render.yaml (Supabase session pooler, far away from the laptop).
    "DB_POOLER_MODE": "session",
    "DB_POOL_PRE_PING": "false",
    "DB_POOL_RECYCLE_SECONDS": "240",
    "DB_POOL_IDLE_PING_SECONDS": "30",
    "DB_POOL_SIZE": "5",
    "DB_MAX_OVERFLOW": "10",
    "DB_POOL_TIMEOUT_SECONDS": "15",
}


def build_env(render_env: dict[str, str]) -> dict[str, str]:
    missing = [k for k in COPIED if not (render_env.get(k) or "").strip()]
    if missing:
        raise SystemExit(f"missing in the Render settings: {', '.join(missing)}")
    values = {k: render_env[k].strip() for k in COPIED}
    values.update(FIXED)
    # A fresh secret per build: demo-login tokens of one install are not valid anywhere else.
    values["AUTH_DEV_SIGNING_SECRET"] = secrets.token_urlsafe(48)
    return values


def _quote(value: str) -> str:
    # Single-quoted dotenv value: only backslash and single quote are escapes, so '#', spaces and '%' stay literal.
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def write_env(values: dict[str, str], dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(f"{k}={_quote(v)}\n" for k, v in values.items())
    dest.write_bytes(text.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print(__doc__)
        return 2
    src, dest = Path(args[0]), Path(args[1])
    render_env = {k: v for k, v in dotenv_values(src, encoding="utf-8").items() if v is not None}
    values = build_env(render_env)
    write_env(values, dest)
    print(f"wrote {dest} with keys: {', '.join(sorted(values))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
