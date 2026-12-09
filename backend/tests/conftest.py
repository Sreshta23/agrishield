"""Test fixtures.

PostgreSQL tests run against a real PostgreSQL server:
  * TEST_DATABASE_URL (owner/superuser URL of a disposable server, e.g. CI service), or
  * an embedded local PostgreSQL started with `pgserver` (default).
A fresh database is created per session, the Supabase shim is applied when Supabase's `auth` schema is
absent, migrations are run as the owner, and the application connects as the least-privilege runtime
role `agrishield_api` so grants and policies are exercised exactly as in production.
"""

from __future__ import annotations

import os
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pytest

from agrishield.config import load_settings

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "db" / "supabase_local_shim.sql"
DEV_SECRET = "test-dev-signing-secret-" + "x" * 32


def _server_uri(tmp_root: Path) -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return url.replace("postgresql+psycopg://", "postgresql://")
    import pgserver

    pgdata = Path(os.environ.get("AGRISHIELD_TEST_PGDATA", tmp_root / "pgdata"))
    pgdata.mkdir(parents=True, exist_ok=True)
    return pgserver.get_server(str(pgdata), cleanup_mode="stop").get_uri()


@dataclass
class Db:
    owner_uri: str  # psycopg URI (owner)
    api_uri: str  # psycopg URI (agrishield_api)

    def sqla(self, uri: str) -> str:
        return uri.replace("postgresql://", "postgresql+psycopg://", 1)

    def owner(self, autocommit: bool = True) -> psycopg.Connection:
        return psycopg.connect(self.owner_uri, autocommit=autocommit)


def _with_db(uri: str, dbname: str) -> str:
    base, _, query = uri.partition("?")
    base = base.rsplit("/", 1)[0] + "/" + dbname
    return base + ("?" + query if query else "")


def _with_user(uri: str, user: str) -> str:
    scheme, rest = uri.split("://", 1)
    _creds, host = rest.split("@", 1) if "@" in rest else ("", rest)
    password = os.environ.get("TEST_API_ROLE_PASSWORD")
    creds = f"{user}:{password}" if password else user
    return f"{scheme}://{creds}@{host}"


def create_database(server_uri: str) -> tuple[str, str]:
    dbname = f"agrishield_test_{secrets.token_hex(4)}"
    with psycopg.connect(server_uri, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    owner_uri = _with_db(server_uri, dbname)
    with psycopg.connect(owner_uri, autocommit=True) as conn:
        has_auth = conn.execute("SELECT to_regprocedure('auth.uid()') IS NOT NULL").fetchone()[0]
        if not has_auth:
            conn.execute(SHIM.read_text(encoding="utf-8"))
    return dbname, owner_uri


def migrate(owner_uri: str, target: str = "head", downgrade: bool = False) -> None:
    from flask_migrate import downgrade as fm_downgrade
    from flask_migrate import upgrade as fm_upgrade

    from agrishield import create_app

    sqla = owner_uri.replace("postgresql://", "postgresql+psycopg://", 1)
    os.environ["ALEMBIC_SKIP_LOGGING_CONFIG"] = "1"
    app = create_app(base_settings(sqla, sqla, Path(".")))
    with app.app_context():
        (fm_downgrade if downgrade else fm_upgrade)(revision=target)


def base_settings(database_url: str, migration_url: str | None, storage_root: Path, **overrides):
    env = {
        "APP_ENV": "test",
        "DATABASE_URL": database_url,
        "MIGRATION_DATABASE_URL": migration_url or "",
        "AUTH_DEV_LOGIN_ENABLED": "true",
        "AUTH_DEV_SIGNING_SECRET": DEV_SECRET,
        "AUTH_JWT_ISSUER": "https://example-project.supabase.co/auth/v1",
        "AUTH_JWT_HS256_SECRET": "legacy-hs256-secret-for-tests-" + "y" * 16,
        "STORAGE_BACKEND": "local",
        "STORAGE_LOCAL_ROOT": str(storage_root),
        "STORAGE_SIGNING_SECRET": "storage-signing-secret-for-tests",
        "PUBLIC_API_BASE_URL": "http://testserver",
        "CORS_ALLOWED_ORIGINS": "http://localhost:5173",
        "LOG_LEVEL": "WARNING",
        "JOB_MAX_ATTEMPTS": "3",
    }
    env.update(overrides)
    return load_settings(env)


@pytest.fixture(scope="session")
def pg(tmp_path_factory) -> Iterator[Db]:
    try:
        server = _server_uri(tmp_path_factory.mktemp("pg"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    dbname, owner_uri = create_database(server)
    migrate(owner_uri)
    with psycopg.connect(owner_uri, autocommit=True) as conn:
        if not os.environ.get("TEST_API_ROLE_PASSWORD"):
            conn.execute("ALTER ROLE agrishield_api WITH LOGIN")
    yield Db(owner_uri=owner_uri, api_uri=_with_user(owner_uri, "agrishield_api"))
    with psycopg.connect(server, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')


@pytest.fixture(scope="session")
def server_uri(pg: Db) -> str:
    return pg.owner_uri.rsplit("/", 1)[0] + "/postgres"


@pytest.fixture(scope="session")
def app(pg: Db, tmp_path_factory):
    from agrishield import create_app

    storage = tmp_path_factory.mktemp("objects")
    settings = base_settings(pg.sqla(pg.api_uri), pg.sqla(pg.owner_uri), storage)
    application = create_app(settings)
    application.config["TESTING"] = True
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def ctx(app):
    with app.app_context():
        yield
        from agrishield.extensions import db

        db.session.remove()


# ---- data factories ------------------------------------------------------------------------------
@dataclass
class Tenant:
    org_id: uuid.UUID
    users: dict[str, uuid.UUID]
    farmer_id: uuid.UUID
    field_id: uuid.UUID
    event_id: uuid.UUID


SQUARE = {
    "type": "Polygon",
    "coordinates": [[[78.40, 17.40], [78.406, 17.40], [78.406, 17.4045], [78.40, 17.4045], [78.40, 17.40]]],
}


def make_tenant(app, roles=("admin", "analyst", "reviewer", "farmer", "farmer2")) -> Tenant:
    """Create an organization with one user per role (plus a second farmer) and a field/event."""
    from datetime import date

    from agrishield.extensions import db
    from agrishield.models import AgriculturalField, DisasterEvent, Farmer, Organization, Profile, ProfileRole
    from agrishield.services.geometry import validate_boundary

    with app.app_context():
        org = Organization(name="Org " + secrets.token_hex(3), slug="org-" + secrets.token_hex(4))
        db.session.add(org)
        db.session.flush()
        users = {}
        for r in roles:
            pid = uuid.uuid4()
            db.session.add(Profile(id=pid, display_name=f"{r} user", status="active"))
            db.session.flush()
            db.session.add(
                ProfileRole(profile_id=pid, org_id=org.id, role_code="farmer" if r == "farmer2" else r)
            )
            users[r] = pid
        farmer = Farmer(
            org_id=org.id, external_ref="F-" + secrets.token_hex(3), profile_id=users.get("farmer")
        )
        db.session.add(farmer)
        db.session.flush()
        g = validate_boundary(SQUARE)
        field = AgriculturalField(
            org_id=org.id,
            farmer_id=farmer.id,
            name="Test field",
            boundary_geojson=g.geojson,
            area_m2=g.area_m2,
            area_method=g.area_method,
            bbox=g.bbox,
            centroid_lon=g.centroid[0],
            centroid_lat=g.centroid[1],
            validation_status="valid",
            validation_notes=[],
        )
        event = DisasterEvent(
            org_id=org.id,
            event_type="flood",
            name="Test flood",
            started_on=date(2026, 7, 2),
            status="verified",
        )
        db.session.add_all([field, event])
        db.session.commit()
        tenant = Tenant(org_id=org.id, users=users, farmer_id=farmer.id, field_id=field.id, event_id=event.id)
        db.session.remove()
        return tenant


@pytest.fixture()
def tenant(app, pg) -> Tenant:
    return make_tenant(app)


def auth(app, profile_id: uuid.UUID, org_id: uuid.UUID | None = None) -> dict[str, str]:
    from agrishield.auth.tokens import issue_dev_token

    headers = {"Authorization": f"Bearer {issue_dev_token(app.config['SETTINGS'], profile_id)}"}
    if org_id:
        headers["X-Org-Id"] = str(org_id)
    return headers


def drain_jobs(app) -> int:
    from agrishield.extensions import db
    from agrishield.worker import run_once

    n = 0
    with app.app_context():
        while run_once("test-worker") is not None:
            n += 1
            db.session.remove()
        db.session.remove()
    return n
