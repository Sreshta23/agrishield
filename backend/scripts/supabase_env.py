"""Build Supabase connection settings from the git-ignored ``backend/.env.supabase``. Never prints secrets.

python scripts/supabase_env.py check          # connect as owner, report server facts
python scripts/supabase_env.py run <command…> # run with DATABASE_URL/MIGRATION_DATABASE_URL set
"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

ENV_FILE = Path(__file__).resolve().parents[1] / ".env.supabase"


def load() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    missing = [
        k
        for k in ("SUPABASE_URL", "SUPABASE_PROJECT_REF", "SUPABASE_POOLER_HOST", "SUPABASE_DB_PASSWORD")
        if not out.get(k)
    ]
    if missing:
        raise SystemExit(f"missing in .env.supabase: {', '.join(missing)}")
    return out


def url(user: str, password: str, env: dict[str, str], driver: str = "postgresql", port: int = 5432) -> str:
    ref, host = env["SUPABASE_PROJECT_REF"], env["SUPABASE_POOLER_HOST"]
    return f"{driver}://{user}.{ref}:{quote(password, safe='')}@{host}:{port}/postgres?sslmode=require"


def owner_url(env: dict[str, str], driver: str = "postgresql") -> str:
    return url("postgres", env["SUPABASE_DB_PASSWORD"], env, driver)


def check() -> None:
    import psycopg

    env = load()
    with psycopg.connect(owner_url(env), connect_timeout=15) as conn:
        q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        print("connected as:", q("select current_user"))
        print("server:", q("show server_version"))
        print("auth.uid() present:", q("select to_regprocedure('auth.uid()') is not null"))
        print(
            "storage schema present:", q("select exists(select 1 from pg_namespace where nspname='storage')")
        )
        print("public tables:", q("select count(*) from pg_tables where schemaname='public'"))
        print("alembic_version:", q("select to_regclass('public.alembic_version') is not null"))
        print(
            "agrishield_api role exists:",
            q("select exists(select 1 from pg_roles where rolname='agrishield_api')"),
        )


def run_with_supabase(argv: list[str]) -> int:
    """Run a command against Supabase: database (app role, owner for migrations), Auth JWKS and Storage."""
    import os
    import subprocess

    env = load()
    child = dict(os.environ)
    child["MIGRATION_DATABASE_URL"] = owner_url(env, "postgresql+psycopg")
    api_pw = env.get("AGRISHIELD_API_DB_PASSWORD")
    child["DATABASE_URL"] = (
        url("agrishield_api", api_pw, env, "postgresql+psycopg")
        if api_pw
        else child["MIGRATION_DATABASE_URL"]
    )
    base = env["SUPABASE_URL"].rstrip("/")
    child.update(
        AUTH_JWT_ISSUER=f"{base}/auth/v1",
        AUTH_JWKS_URL=f"{base}/auth/v1/.well-known/jwks.json",
        STORAGE_BACKEND="supabase",
        SUPABASE_URL=base,
        SUPABASE_SERVICE_ROLE_KEY=env.get("SUPABASE_SERVICE_ROLE_KEY", ""),
        DB_POOLER_MODE="session",
        # Supabase is far away (Sydney): skip the per-request ping round trip, recycle connections sooner.
        DB_POOL_PRE_PING="false",
        DB_POOL_RECYCLE_SECONDS="240",
        DB_POOL_IDLE_PING_SECONDS="30",
    )
    # The Supabase session pooler allows 30 server connections per user (dashboard: Database > Settings).
    # API (up to 15) + worker (up to 3) stays well under it, leaving room for a second worker or a restart.
    # Requests beyond the pool wait up to DB_POOL_TIMEOUT_SECONDS for a free connection instead of failing.
    is_worker = "worker" in argv
    child.setdefault("DB_POOL_SIZE", "2" if is_worker else "5")
    child.setdefault("DB_MAX_OVERFLOW", "1" if is_worker else "10")
    child.setdefault("DB_POOL_TIMEOUT_SECONDS", "15")
    return subprocess.call(argv, env=child)  # noqa: S603 - operator-supplied local command


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        check()
    elif sys.argv[1:2] == ["run"] and len(sys.argv) > 2:
        sys.exit(run_with_supabase(sys.argv[2:]))
    else:
        raise SystemExit(__doc__)
