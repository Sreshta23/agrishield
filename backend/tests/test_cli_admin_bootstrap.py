"""`flask admin bootstrap`: makes the first administrator once, and is refused afterwards."""

from __future__ import annotations

import uuid

import psycopg

from .conftest import _with_user, base_settings, create_database, migrate


def _fresh_app(server_uri: str, tmp_path):
    from agrishield import create_app

    dbname, owner_uri = create_database(server_uri)
    migrate(owner_uri)
    sqla = lambda u: u.replace("postgresql://", "postgresql+psycopg://", 1)  # noqa: E731
    app = create_app(base_settings(sqla(_with_user(owner_uri, "agrishield_api")), sqla(owner_uri), tmp_path))
    return app, owner_uri, dbname


def test_bootstrap_creates_first_admin_once(server_uri, tmp_path):
    app, owner_uri, dbname = _fresh_app(server_uri, tmp_path)
    try:
        pid, other = uuid.uuid4(), uuid.uuid4()
        with psycopg.connect(owner_uri, autocommit=True) as conn:
            for p in (pid, other):
                conn.execute("INSERT INTO profiles (id, display_name) VALUES (%s, 'Pilot person')", (p,))
        runner = app.test_cli_runner()
        args = ["admin", "bootstrap", "--org-name", "Pilot Insurer", "--org-slug", "pilot-insurer"]

        missing = runner.invoke(args=[*args, "--profile-id", str(uuid.uuid4())])
        assert missing.exit_code != 0 and "sign in to the app once" in missing.output

        ok = runner.invoke(args=[*args, "--profile-id", str(pid)])
        assert ok.exit_code == 0, ok.output
        with psycopg.connect(owner_uri) as conn:
            status = conn.execute("SELECT status FROM profiles WHERE id = %s", (pid,)).fetchone()[0]
            roles = conn.execute(
                "SELECT r.role_code, o.slug FROM profile_roles r JOIN organizations o ON o.id = r.org_id "
                "WHERE r.profile_id = %s",
                (pid,),
            ).fetchall()
            audit = conn.execute(
                "SELECT actor_type FROM audit_logs WHERE action = 'admin.bootstrap' AND target_id = %s",
                (str(pid),),
            ).fetchall()
        assert status == "active" and roles == [("admin", "pilot-insurer")] and audit == [("system",)]

        again = runner.invoke(args=[*args, "--profile-id", str(other)])
        assert again.exit_code != 0 and "already exists" in again.output
    finally:
        from agrishield.extensions import db

        with app.app_context():
            db.engine.dispose()
        with psycopg.connect(server_uri, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
