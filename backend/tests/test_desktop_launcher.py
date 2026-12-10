"""Desktop launcher: one local process serves the API, the job worker and the website on localhost:5173.

Run with ``uv run --with waitress==3.0.2 pytest tests/test_desktop_launcher.py`` (waitress is installed only into
the desktop package's runtime, never into the project environment).
"""

import socket
from pathlib import Path

import pytest

# Plain `uv run pytest` (no waitress in the project environment) skips this file instead of failing.
pytest.importorskip("waitress")

from agrishield_desktop import launcher


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def busy_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    yield s.getsockname()[1]
    s.close()


# ---- config ---------------------------------------------------------------------------------------------------
def test_paths_resolved_against_home_with_spaces_and_unicode(tmp_path, monkeypatch):
    home = tmp_path / "Rāju" / "AgriShield AI"
    (home / "config").mkdir(parents=True)
    (home / "config" / "agrishield.env").write_text(
        "GEE_SERVICE_ACCOUNT_KEY=config\\gee-key.json\nWEB_DIST_DIR=web\n"
        "RF_SEVERITY_MODEL=models/rf-v1/rf_severity.joblib\nAPP_ENV=demo\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("APP_ENV", raising=False)
    env = launcher.load_desktop_env(home)
    assert Path(env["GEE_SERVICE_ACCOUNT_KEY"]) == home / "config" / "gee-key.json"
    assert Path(env["WEB_DIST_DIR"]) == home / "web"
    assert Path(env["RF_SEVERITY_MODEL"]) == home / "models" / "rf-v1" / "rf_severity.joblib"
    assert env["APP_ENV"] == "demo"
    import os

    assert os.environ["APP_ENV"] == "demo"
    assert Path(os.environ["WEB_DIST_DIR"]) == home / "web"


def test_config_overrides_existing_environment(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "agrishield.env").write_text("IMAGERY_PROVIDER=earthengine\n", encoding="utf-8")
    monkeypatch.setenv("IMAGERY_PROVIDER", "fixture")
    launcher.load_desktop_env(tmp_path)
    import os

    assert os.environ["IMAGERY_PROVIDER"] == "earthengine"


def test_missing_config_is_startup_error(tmp_path):
    with pytest.raises(launcher.StartupError, match="config"):
        launcher.load_desktop_env(tmp_path)


def test_install_dir_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGRISHIELD_HOME", str(tmp_path))
    assert launcher.install_dir() == tmp_path


def test_install_dir_is_parent_of_runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("AGRISHIELD_HOME", raising=False)
    monkeypatch.setattr(launcher.sys, "executable", str(tmp_path / "runtime" / "python.exe"))
    assert launcher.install_dir() == tmp_path


# ---- port ------------------------------------------------------------------------------------------------------
def test_port_free():
    assert launcher.port_state("127.0.0.1", free_port()) == "free"


def test_port_taken_by_agrishield(requests_mock, busy_port):
    requests_mock.get(f"http://127.0.0.1:{busy_port}/healthz", json={"status": "ok"})
    assert launcher.port_state("127.0.0.1", busy_port) == "agrishield"


def test_port_taken_by_other(requests_mock, busy_port):
    requests_mock.get(f"http://127.0.0.1:{busy_port}/healthz", status_code=404, text="<html>vite</html>")
    assert launcher.port_state("127.0.0.1", busy_port) == "other"


# ---- main ------------------------------------------------------------------------------------------------------
class Calls:
    def __init__(self):
        self.browser: list[str] = []
        self.serve: list[dict] = []
        self.worker_started = 0
        self.worker_stopped = 0


@pytest.fixture()
def fake(monkeypatch, tmp_path):
    calls = Calls()
    monkeypatch.setenv("AGRISHIELD_HOME", str(tmp_path))
    monkeypatch.delenv("AGRISHIELD_NO_BROWSER", raising=False)
    monkeypatch.setattr(launcher, "load_desktop_env", lambda home: {"WEB_DIST_DIR": str(home / "web")})
    monkeypatch.setenv("WEB_DIST_DIR", str(tmp_path / "web"))
    monkeypatch.setattr(launcher, "port_state", lambda host, port: "free")
    monkeypatch.setattr(launcher, "create_app", lambda: object())
    monkeypatch.setattr(launcher, "register_web", lambda app, dist: None)
    monkeypatch.setattr(launcher, "check_database", lambda app: None)
    monkeypatch.setattr(launcher, "extend_idle_transaction_timeout", lambda app: None)
    monkeypatch.setattr(launcher, "_open_browser_soon", lambda: calls.browser.append(launcher.URL))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.browser.append(url))

    def start(app):
        calls.worker_started += 1
        return "handle"

    def stop(handle, timeout=30.0):
        calls.worker_stopped += 1

    monkeypatch.setattr(launcher.embedded_worker, "start", start)
    monkeypatch.setattr(launcher.embedded_worker, "stop", stop)
    monkeypatch.setattr(launcher.waitress, "serve", lambda app, **kw: calls.serve.append(kw))
    return calls


def test_main_serves_and_starts_worker(fake):
    assert launcher.main([]) == 0
    assert fake.serve == [{"host": "127.0.0.1", "port": 5173, "threads": 8}]
    assert fake.worker_started == 1 and fake.worker_stopped == 1
    assert fake.browser == ["http://localhost:5173"]


def test_main_no_browser_for_smoke_test(fake, monkeypatch):
    monkeypatch.setenv("AGRISHIELD_NO_BROWSER", "1")
    assert launcher.main([]) == 0
    assert fake.browser == []


def test_main_opens_running_app_and_exits_0(fake, monkeypatch):
    monkeypatch.setattr(launcher, "port_state", lambda host, port: "agrishield")
    assert launcher.main([]) == 0
    assert fake.browser == ["http://localhost:5173"]
    assert fake.serve == [] and fake.worker_started == 0


def test_main_other_port_owner_returns_1_with_message(fake, monkeypatch, capsys):
    monkeypatch.setattr(launcher, "port_state", lambda host, port: "other")
    assert launcher.main([]) == 1
    out = capsys.readouterr().out
    assert "5173" in out
    assert fake.serve == []


def test_main_db_unreachable_message(fake, monkeypatch, capsys):
    def unreachable(app):
        raise launcher.StartupError(launcher.NO_DATABASE)

    monkeypatch.setattr(launcher, "check_database", unreachable)
    assert launcher.main([]) == 1
    out = capsys.readouterr().out
    assert "Internet" in out and "Traceback" not in out
    assert fake.serve == [] and fake.worker_started == 0


def test_check_database_wraps_connection_errors():
    from agrishield import create_app
    from agrishield.config import load_settings

    app = create_app(
        load_settings(
            {
                "APP_ENV": "development",
                "DATABASE_URL": "postgresql://u:p@127.0.0.1:1/agrishield",
                "DB_CONNECT_TIMEOUT_SECONDS": "2",
                "AUTH_DEV_LOGIN_ENABLED": "true",
                "AUTH_DEV_SIGNING_SECRET": "d" * 40,
                "STORAGE_BACKEND": "local",
                "STORAGE_SIGNING_SECRET": "storage-signing-secret-for-tests",
                "LOG_LEVEL": "WARNING",
            }
        )
    )
    with pytest.raises(launcher.StartupError, match="Internet"):
        launcher.check_database(app)


def test_main_already_running_respects_no_browser(fake, monkeypatch):
    monkeypatch.setattr(launcher, "port_state", lambda host, port: "agrishield")
    monkeypatch.setenv("AGRISHIELD_NO_BROWSER", "1")
    assert launcher.main([]) == 0
    assert fake.browser == []


@pytest.mark.postgres
def test_desktop_sessions_outlive_long_imagery_downloads(pg):
    """The app role's 60 s idle-in-transaction timeout killed jobs whose Earth Engine download took longer
    (the worker holds a read transaction open meanwhile); desktop sessions get the job lease length instead."""
    from sqlalchemy import text

    from agrishield import create_app
    from agrishield.extensions import db
    from tests.conftest import base_settings

    app = create_app(base_settings(pg.sqla(pg.api_uri), None, Path(".local/test-objects")))
    launcher.extend_idle_transaction_timeout(app)
    with app.app_context():
        value = db.session.execute(text("SHOW idle_in_transaction_session_timeout")).scalar_one()
        db.session.remove()
    assert value == "10min"
