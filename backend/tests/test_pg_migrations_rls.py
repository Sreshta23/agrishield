"""PostgreSQL integration: migrations, integrity triggers, grants, and RLS policies.

Supabase roles/auth.uid() come from the local shim unless TEST_DATABASE_URL points at a Supabase-like
server. Re-run this file against a client-owned Supabase staging project before release.
"""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest

from .conftest import create_database, make_tenant, migrate

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]


# ---- migrations ----------------------------------------------------------------------------------
def test_migrations_up_down_up_on_empty_database(server_uri):
    dbname, owner = create_database(server_uri)
    try:
        migrate(owner)
        with psycopg.connect(owner) as c:
            assert c.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0006"
            tables = {r[0] for r in c.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
            assert {"insurance_claims", "audit_logs", "damage_assessments", "artifacts"} <= tables
            assert c.execute("SELECT count(*) FROM roles").fetchone()[0] == 4
        migrate(owner, "base", downgrade=True)
        with psycopg.connect(owner) as c:
            left = {r[0] for r in c.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")}
            assert left <= {"alembic_version"}
        migrate(owner)
    finally:
        with psycopg.connect(server_uri, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')


def test_models_match_migrations(pg, app):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import create_engine

    from agrishield.extensions import db

    engine = create_engine(pg.sqla(pg.owner_uri))
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), db.metadata)
    engine.dispose()
    assert diff == []


def test_no_mysql_or_mariadb_in_tracked_sources():
    result = subprocess.run(
        [sys.executable, str(ROOT.parent / "scripts" / "check_no_mysql.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# ---- helpers -------------------------------------------------------------------------------------
def as_role(pg, role: str, sub: uuid.UUID | None = None):
    conn = psycopg.connect(pg.owner_uri)
    conn.execute(f"SET ROLE {role}")
    if sub is not None:
        conn.execute(
            "SELECT set_config('request.jwt.claims', %s, false)",
            (json.dumps({"sub": str(sub), "role": "authenticated"}),),
        )
    return conn


def make_claim(pg, t, status="draft"):
    with pg.owner() as c:
        cid = c.execute(
            "INSERT INTO insurance_claims (org_id, claim_number, farmer_id, field_id, event_id, loss_date) "
            "VALUES (%s, %s, %s, %s, %s, '2026-07-04') RETURNING id",
            (t.org_id, "CLM-" + uuid.uuid4().hex[:8], t.farmer_id, t.field_id, t.event_id),
        ).fetchone()[0]
        if status == "submitted":
            c.execute(
                "UPDATE insurance_claims SET status='submitted', submitted_at=now(), version=2 WHERE id=%s",
                (cid,),
            )
    return cid


# ---- integrity triggers (defense in depth) -------------------------------------------------------
def test_claim_state_machine_enforced_in_database(pg, app):
    t = make_tenant(app)
    cid = make_claim(pg, t)
    with as_role(pg, "agrishield_api") as c:
        with pytest.raises(psycopg.errors.RaiseException, match="invalid claim status transition"):
            c.execute(
                "UPDATE insurance_claims SET status='approved', version=version+1, decided_at=now(), "
                "decided_by=%s, decision_reason='x', submitted_at=now() WHERE id=%s",
                (t.users["reviewer"], cid),
            )
        c.rollback()
        with pytest.raises(psycopg.errors.RaiseException, match="version"):
            c.execute("UPDATE insurance_claims SET description='edit' WHERE id=%s", (cid,))
        c.rollback()
        with pytest.raises(psycopg.errors.RaiseException, match="draft version 1"):
            c.execute(
                "INSERT INTO insurance_claims (org_id, claim_number, farmer_id, field_id, event_id, "
                "loss_date, status, submitted_at) VALUES (%s,'X-1',%s,%s,%s,'2026-07-04','approved', now())",
                (t.org_id, t.farmer_id, t.field_id, t.event_id),
            )


def test_decision_fields_require_decided_status(pg, app):
    t = make_tenant(app)
    cid = make_claim(pg, t, "submitted")
    with pg.owner() as c, pytest.raises(psycopg.errors.CheckViolation):
        c.execute(
            "UPDATE insurance_claims SET status='under_review', version=version+1, decision_reason='x' "
            "WHERE id=%s",
            (cid,),
        )


def test_audit_log_append_only_for_everyone(pg, app):
    with pg.owner() as c:
        c.execute("INSERT INTO audit_logs (actor_type, action, target_type) VALUES ('system','t.test','x')")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            c.execute("UPDATE audit_logs SET action='tampered'")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            c.execute("DELETE FROM audit_logs")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            c.execute("TRUNCATE audit_logs")
    with as_role(pg, "agrishield_api") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("UPDATE audit_logs SET action='tampered'")


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM insurance_claims",
        "TRUNCATE farmers",
        "CREATE TABLE public.sneaky (id int)",
        "UPDATE artifacts SET sha256 = repeat('0', 64)",
        "UPDATE damage_assessments SET affected_area_m2 = 0",
        "DROP TABLE reports",
        "DELETE FROM access_requests",
        "UPDATE access_requests SET requested_role = 'admin'",
    ],
)
def test_api_role_least_privilege(pg, app, sql):
    with as_role(pg, "agrishield_api") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute(sql)


def test_event_date_constraint(pg, app):
    t = make_tenant(app)
    with as_role(pg, "agrishield_api") as c, pytest.raises(psycopg.errors.CheckViolation):
        c.execute(
            "INSERT INTO disaster_events (org_id, event_type, name, started_on, ended_on) "
            "VALUES (%s, 'flood', 'bad', '2026-07-10', '2026-07-01')",
            (t.org_id,),
        )


# ---- RLS (Supabase Data API path) ----------------------------------------------------------------
def visible(conn, table: str) -> set:
    return {r[0] for r in conn.execute(f"SELECT id FROM {table}")}


@pytest.fixture()
def two_tenants(pg, app):
    a, b = make_tenant(app), make_tenant(app)
    ca, cb = make_claim(pg, a), make_claim(pg, b)
    return a, b, ca, cb


def test_rls_anon_denied(pg, two_tenants):
    with as_role(pg, "anon") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM insurance_claims")


def test_rls_owner_farmer_sees_only_own(pg, two_tenants):
    a, _b, ca, cb = two_tenants
    with as_role(pg, "authenticated", a.users["farmer"]) as c:
        assert visible(c, "insurance_claims") == {ca}
        assert visible(c, "agricultural_fields") == {a.field_id}
        assert visible(c, "farmers") == {a.farmer_id}
        assert visible(c, "damage_assessments") == set()  # staff-only evidence


def test_rls_other_farmer_same_org_sees_nothing(pg, two_tenants):
    a, *_ = two_tenants
    with as_role(pg, "authenticated", a.users["farmer2"]) as c:
        assert visible(c, "insurance_claims") == set()
        assert visible(c, "agricultural_fields") == set()


@pytest.mark.parametrize("role", ["analyst", "reviewer", "admin"])
def test_rls_staff_see_own_org_only(pg, two_tenants, role):
    a, _b, ca, cb = two_tenants
    with as_role(pg, "authenticated", a.users[role]) as c:
        claims = visible(c, "insurance_claims")
        assert ca in claims and cb not in claims


def test_rls_disabled_and_revoked_users_see_nothing(pg, app, two_tenants):
    a, _b, ca, _cb = two_tenants
    with pg.owner() as c:
        c.execute("UPDATE profiles SET status='disabled' WHERE id=%s", (a.users["analyst"],))
        c.execute("UPDATE profile_roles SET revoked_at=now() WHERE profile_id=%s", (a.users["reviewer"],))
    for who in ("analyst", "reviewer"):
        with as_role(pg, "authenticated", a.users[who]) as c:
            assert visible(c, "insurance_claims") == set()
            assert visible(c, "organizations") == set()


def test_rls_unknown_subject_sees_nothing(pg, two_tenants):
    with as_role(pg, "authenticated", uuid.uuid4()) as c:
        assert visible(c, "insurance_claims") == set()
        assert visible(c, "profiles") == set()


def test_rls_authenticated_cannot_write_or_read_audit(pg, two_tenants):
    a, _b, ca, _ = two_tenants
    with as_role(pg, "authenticated", a.users["admin"]) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("SELECT * FROM audit_logs")
    with as_role(pg, "authenticated", a.users["analyst"]) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE insurance_claims SET description='x' WHERE id=%s", (ca,))


def test_service_role_has_no_table_access(pg, two_tenants):
    with as_role(pg, "service_role") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM insurance_claims")


def test_server_role_sees_all_tenants(pg, two_tenants):
    _a, _b, ca, cb = two_tenants
    with as_role(pg, "agrishield_api") as c:
        assert {ca, cb} <= visible(c, "insurance_claims")


def test_every_app_table_has_rls_enabled(pg, app):
    with pg.owner() as c:
        rows = c.execute(
            "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND c.relkind='r' AND NOT c.relrowsecurity"
        ).fetchall()
    assert rows == []


def test_claimed_damage_constraints(pg, app):
    """0005: claimed figures are optional, non-negative and limited to the claimable severity levels."""
    tenant = make_tenant(app, roles=("farmer",))
    with pg.owner(autocommit=False) as c:
        base = (
            "INSERT INTO insurance_claims (org_id, claim_number, farmer_id, field_id, event_id, loss_date, {cols}) "
            "VALUES (%s, %s, %s, %s, %s, '2026-07-04', {vals})"
        )
        ids = (tenant.org_id, None, tenant.farmer_id, tenant.field_id, tenant.event_id)
        for n, (cols, vals, ok) in enumerate(
            [
                ("claimed_affected_area_m2, claimed_severity", "12.5, 'high'", True),
                ("claimed_affected_area_m2", "-1", False),
                ("claimed_severity", "'none'", False),
            ]
        ):
            args = (ids[0], f"CLM-T{n}-{tenant.org_id.hex[:6]}", *ids[2:])
            if ok:
                c.execute(base.format(cols=cols, vals=vals), args)
            else:
                with pytest.raises(psycopg.errors.CheckViolation):
                    with c.transaction():
                        c.execute(base.format(cols=cols, vals=vals), args)


def test_rls_access_requests_visible_only_to_their_owner(pg, app):
    """0006: a signed-up person reads only their own request through the Data API; nobody can write."""
    t = make_tenant(app, roles=("admin",))
    me, other = uuid.uuid4(), uuid.uuid4()
    with pg.owner() as c:
        for pid in (me, other):
            c.execute("INSERT INTO profiles (id) VALUES (%s)", (pid,))
        mine = c.execute(
            "INSERT INTO access_requests (profile_id, org_id, requested_role) VALUES (%s, %s, 'farmer') RETURNING id",
            (me, t.org_id),
        ).fetchone()[0]
        c.execute(
            "INSERT INTO access_requests (profile_id, org_id, requested_role) VALUES (%s, %s, 'analyst')",
            (other, t.org_id),
        )
    with as_role(pg, "authenticated", me) as c:
        assert visible(c, "access_requests") == {mine}
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE access_requests SET status = 'approved'")
    with as_role(pg, "authenticated", t.users["admin"]) as c:
        assert visible(c, "access_requests") == set()  # admins decide through Flask, which audits it
    with as_role(pg, "anon") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT * FROM access_requests")


def test_access_request_constraints(pg, app):
    t = make_tenant(app, roles=("admin",))
    pid = uuid.uuid4()
    with pg.owner(autocommit=False) as c:
        c.execute("INSERT INTO profiles (id) VALUES (%s)", (pid,))
        ins = "INSERT INTO access_requests (profile_id, org_id, requested_role, status, decided_at, decision_note) "
        bad = [
            (ins + "VALUES (%s, %s, 'admin', 'pending', NULL, NULL)", psycopg.errors.CheckViolation),
            (ins + "VALUES (%s, %s, 'farmer', 'approved', NULL, NULL)", psycopg.errors.CheckViolation),
            (ins + "VALUES (%s, %s, 'farmer', 'rejected', now(), NULL)", psycopg.errors.CheckViolation),
        ]
        for sql, err in bad:
            c.execute("SAVEPOINT s")
            with pytest.raises(err):
                c.execute(sql, (pid, t.org_id))
            c.execute("ROLLBACK TO SAVEPOINT s")
        c.execute(ins + "VALUES (%s, %s, 'farmer', 'pending', NULL, NULL)", (pid, t.org_id))
        c.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.UniqueViolation):  # one pending request per person and organisation
            c.execute(ins + "VALUES (%s, %s, 'analyst', 'pending', NULL, NULL)", (pid, t.org_id))
        c.execute("ROLLBACK TO SAVEPOINT s")
        c.rollback()
