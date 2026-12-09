"""Single-process hosting (Render free plan): the job worker runs as a thread inside the API process."""

import threading
import time


def test_embedded_worker_polls_inside_an_app_context_and_stops(app, monkeypatch):
    import agrishield.worker as worker
    from agrishield import embedded_worker

    seen = threading.Event()
    calls = []

    def fake_run_once(wid):
        from flask import current_app

        calls.append(current_app.name)  # raises outside an app context
        seen.set()
        return None

    monkeypatch.setattr(worker, "run_once", fake_run_once)
    handle = embedded_worker.start(app)
    assert seen.wait(5), "worker thread never polled"
    embedded_worker.stop(handle, timeout=5)
    assert not handle.thread.is_alive()
    assert handle.thread.daemon and calls


def test_embedded_worker_restarts_after_an_unexpected_crash(app, monkeypatch):
    import agrishield.worker as worker
    from agrishield import embedded_worker

    calls = {"n": 0}
    again = threading.Event()

    def flaky(wid):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("bug in a job handler")
        again.set()
        return None

    monkeypatch.setattr(worker, "run_once", flaky)
    monkeypatch.setattr(embedded_worker, "RESTART_DELAY_S", 0.05)
    handle = embedded_worker.start(app)
    assert again.wait(5), "worker did not come back after a crash"
    embedded_worker.stop(handle, timeout=5)


def test_gunicorn_hook_starts_worker_only_when_enabled(app, monkeypatch):
    import importlib.util
    from pathlib import Path

    from agrishield import embedded_worker

    spec = importlib.util.spec_from_file_location(
        "gconf", Path(__file__).resolve().parents[1] / "gunicorn.conf.py"
    )
    gconf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gconf)

    started = []
    monkeypatch.setattr(embedded_worker, "start", lambda a: started.append(a) or "handle")

    class FakeWorker:
        wsgi = app

    monkeypatch.delenv("RUN_EMBEDDED_WORKER", raising=False)
    gconf.post_worker_init(FakeWorker())
    assert started == []
    monkeypatch.setenv("RUN_EMBEDDED_WORKER", "true")
    gconf.post_worker_init(FakeWorker())
    assert started == [app]
    time.sleep(0)
