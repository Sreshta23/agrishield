"""Run the job worker as a background thread of the API process (RUN_EMBEDDED_WORKER=true).

For single-process hosts such as the Render free plan, which has no separate background-worker service. The
thread uses the same loop as ``flask worker run`` (leases, retries, database back-off). If the loop ever dies
from an unexpected error it is logged and restarted, so jobs never silently stop being processed.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from flask import Flask

log = logging.getLogger(__name__)
RESTART_DELAY_S = 10.0


@dataclass
class Handle:
    thread: threading.Thread
    stop_event: threading.Event


def start(app: Flask) -> Handle:
    stop_event = threading.Event()

    def loop() -> None:
        from . import worker

        while not stop_event.is_set():
            try:
                with app.app_context():
                    worker.run_forever(stop_event=stop_event)
            except Exception:  # keep processing jobs; log.exception records the traceback
                log.exception("embedded worker crashed; restarting")
                stop_event.wait(RESTART_DELAY_S)

    thread = threading.Thread(target=loop, name="agrishield-embedded-worker", daemon=True)
    thread.start()
    log.info("embedded worker thread started")
    return Handle(thread, stop_event)


def stop(handle: Handle, timeout: float = 30.0) -> None:
    """Ask the loop to finish its current job and exit."""
    handle.stop_event.set()
    handle.thread.join(timeout)
