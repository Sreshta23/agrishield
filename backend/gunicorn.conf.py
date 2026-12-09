"""gunicorn settings for single-host deployments (Render). Usage: gunicorn -c gunicorn.conf.py 'agrishield:create_app()'

One process (the free plan has 512 MB; rate limits stay consistent), 8 threads. With RUN_EMBEDDED_WORKER=true the
satellite job worker runs as a thread in the same process.
"""

import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
workers = 1
worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "8"))
timeout = 120
graceful_timeout = 60
accesslog = None  # the app writes its own structured access log

_handle = None


def _enabled() -> bool:
    return os.environ.get("RUN_EMBEDDED_WORKER", "").strip().lower() in {"1", "true", "yes"}


def post_worker_init(worker):
    global _handle
    if _enabled():
        from agrishield import embedded_worker

        _handle = embedded_worker.start(worker.wsgi)


def worker_exit(server, worker):
    if _handle is not None:
        from agrishield import embedded_worker

        embedded_worker.stop(_handle, timeout=graceful_timeout - 5)
