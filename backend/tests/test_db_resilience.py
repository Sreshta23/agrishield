"""Database blips must not surface as errors: stale pooled connections are replaced, the worker keeps running,
and when a request does fail the log says why."""

from __future__ import annotations

import logging
import threading
import time

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from .conftest import base_settings


def _app(pg, tmp_path, **env):
    from agrishield import create_app

    settings = base_settings(
        pg.sqla(pg.api_uri),
        pg.sqla(pg.owner_uri),
        tmp_path,
        DB_POOL_PRE_PING="false",
        DB_POOL_SIZE="1",
        DB_MAX_OVERFLOW="0",
        **env,
    )
    return create_app(settings)


def _backend_pid(app) -> int:
    from agrishield.extensions import db

    with app.app_context():
        pid = db.session.execute(text("SELECT pg_backend_pid()")).scalar_one()
        db.session.remove()  # back to the pool, still open
    return pid


def _kill(pg, pid: int) -> None:
    with pg.owner() as c:
        c.execute("SELECT pg_terminate_backend(%s)", (pid,))


def test_idle_connection_dropped_by_the_server_is_replaced(pg, tmp_path):
    """What a pooler restart or idle timeout does to a pooled connection; the next request must still work."""
    from agrishield.extensions import db

    app = _app(pg, tmp_path, DB_POOL_IDLE_PING_SECONDS="1")
    first = _backend_pid(app)
    _kill(pg, first)
    time.sleep(1.2)  # past the idle threshold, so the pool tests the connection before handing it out
    with app.app_context():
        second = db.session.execute(text("SELECT pg_backend_pid()")).scalar_one()
        db.session.remove()
        db.engine.dispose()
    assert second != first


def test_without_the_idle_ping_the_same_drop_fails_the_request(pg, tmp_path):
    """Control for the test above: proves the ping is what saves the request."""
    from agrishield.extensions import db

    app = _app(pg, tmp_path, DB_POOL_IDLE_PING_SECONDS="0")
    _kill(pg, _backend_pid(app))
    with app.app_context():
        with pytest.raises(OperationalError):
            db.session.execute(text("SELECT 1")).scalar_one()
        db.session.rollback()
        db.session.remove()
        db.engine.dispose()


def test_worker_keeps_running_through_a_database_blip(app, monkeypatch):
    import agrishield.worker as worker

    calls = {"n": 0}
    stop = threading.Event()
    waits: list[float] = []

    class FastStop(threading.Event):
        def is_set(self) -> bool:
            return stop.is_set()

        def wait(self, timeout=None) -> bool:
            waits.append(timeout)
            return stop.is_set()

    def flaky_run_once(_wid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("UPDATE processing_jobs", {}, Exception("terminating connection"))
        stop.set()
        return None

    monkeypatch.setattr(worker, "run_once", flaky_run_once)
    with app.app_context():
        worker.run_forever(stop_event=FastStop())
    assert calls["n"] == 2  # it retried instead of exiting
    assert waits[0] == 2  # first back-off step


def test_database_unavailable_logs_the_reason(app):
    from agrishield.extensions import db

    records: list[logging.LogRecord] = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(record)

    logger = logging.getLogger("agrishield.errors")
    handler = Grab(level=logging.ERROR)
    logger.addHandler(handler)
    try:
        err = OperationalError("SELECT 1", {}, Exception("FATAL: Max client connections reached"))
        with app.test_request_context("/api/v1/me"):
            response = app.handle_user_exception(err)
            db.session.remove()
    finally:
        logger.removeHandler(handler)
    assert response.status_code == 503
    assert records and "Max client connections reached" in records[0].detail
