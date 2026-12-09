"""Write the values to paste into Render ("Add from .env"), from backend/.env.supabase and backend/.env.

python deploy/render/make_render_env.py <site-url> <u-net-space-url>
  e.g. https://agrishield.onrender.com https://owner-agrishield-unet.hf.space

Writes two git-ignored files (never printed):
  backend/.env.render   -> paste into the agrishield-api service
  frontend/.env.render  -> paste into the agrishield static site (public values only)
The API connects as the least-privilege agrishield_api role; the schema-owner password is not included.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend" / "scripts"))

from supabase_env import load, url  # noqa: E402


def _read(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def main(site: str, space: str) -> None:
    site, space = site.rstrip("/"), space.rstrip("/")
    if not (site.startswith("https://") and space.startswith("https://")):
        raise SystemExit("both URLs must start with https://")
    sb = load()
    local = _read(ROOT / "backend" / ".env")
    base = sb["SUPABASE_URL"].rstrip("/")
    api = {
        "DATABASE_URL": url("agrishield_api", sb["AGRISHIELD_API_DB_PASSWORD"], sb, "postgresql+psycopg"),
        "SUPABASE_URL": base,
        "SUPABASE_SERVICE_ROLE_KEY": sb["SUPABASE_SERVICE_ROLE_KEY"],
        "AUTH_JWT_ISSUER": f"{base}/auth/v1",
        "AUTH_JWKS_URL": f"{base}/auth/v1/.well-known/jwks.json",
        "GEE_PROJECT": local["GEE_PROJECT"],
        "CORS_ALLOWED_ORIGINS": site,
        "PUBLIC_API_BASE_URL": site,
        "ML_PREVIEW_REMOTE_URL": space,
    }
    web = {"VITE_SUPABASE_URL": base, "VITE_SUPABASE_ANON_KEY": sb["SUPABASE_ANON_KEY"]}
    for path, values in ((ROOT / "backend" / ".env.render", api), (ROOT / "frontend" / ".env.render", web)):
        path.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8", newline="\n")
        print(f"wrote {path.relative_to(ROOT)} ({len(values)} values)")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
