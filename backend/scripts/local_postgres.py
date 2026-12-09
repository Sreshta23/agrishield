"""Start a LOCAL PostgreSQL (embedded `pgserver`) for development and print connection URLs.

This is real PostgreSQL 16 running on 127.0.0.1 with trust authentication. It is for a developer
workstation only. Staging/production use the client's Supabase project.

Usage:
    uv run python scripts/local_postgres.py            # start (or reuse) and print URLs
    uv run python scripts/local_postgres.py --reset    # drop and recreate the `agrishield` database
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pgserver
import psycopg

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "db" / "supabase_local_shim.sql"


def default_pgdata() -> Path:
    # Keep the cluster outside synced folders (e.g. OneDrive) to avoid file-locking problems.
    base = os.environ.get("AGRISHIELD_PGDATA")
    if base:
        return Path(base)
    local = os.environ.get("LOCALAPPDATA") or os.path.join(Path.home(), ".local", "share")
    return Path(local) / "agrishield" / "pgdata"


def start(pgdata: Path) -> str:
    pgdata.mkdir(parents=True, exist_ok=True)
    server = pgserver.get_server(str(pgdata), cleanup_mode=None)  # keep running after exit
    return server.get_uri()


def ensure_database(admin_uri: str, dbname: str, reset: bool) -> str:
    with psycopg.connect(admin_uri, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone()
        if exists and reset:
            conn.execute(f'DROP DATABASE "{dbname}" WITH (FORCE)')
            exists = None
        if not exists:
            conn.execute(f'CREATE DATABASE "{dbname}"')
    db_uri = admin_uri.rsplit("/", 1)[0] + f"/{dbname}"
    with psycopg.connect(db_uri, autocommit=True) as conn:
        conn.execute(SHIM.read_text(encoding="utf-8"))
    return db_uri


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="agrishield")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    admin_uri = start(default_pgdata())
    db_uri = ensure_database(admin_uri, args.db, args.reset)
    host_part = db_uri.split("@", 1)[1]
    print("Local PostgreSQL is running. Add to backend/.env:")
    print(f"MIGRATION_DATABASE_URL=postgresql+psycopg://postgres@{host_part}?sslmode=disable")
    print(f"DATABASE_URL=postgresql+psycopg://agrishield_api@{host_part}?sslmode=disable")
    print(
        "Then run: uv run flask --app agrishield db upgrade && uv run flask --app agrishield dev enable-api-login"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
