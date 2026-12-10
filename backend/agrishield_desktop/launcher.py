"""Start AgriShield AI on this computer: API + job worker + website in one process at http://localhost:5173.

The desktop shortcut runs ``runtime\\python.exe -I -m agrishield_desktop`` from the install folder. Settings come
from ``config\\agrishield.env`` in that folder (written by the installer build, never by hand); relative file paths
in it are resolved against the install folder. The app itself is the unchanged ``agrishield.create_app()``.
Closing the console window stops everything.
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import traceback
import webbrowser
from pathlib import Path
from typing import Literal

import requests
import waitress
from dotenv import dotenv_values
from flask import Flask
from sqlalchemy import event, text

from agrishield import create_app, embedded_worker
from agrishield.extensions import db

from .web import register_web

HOST = "127.0.0.1"
PORT = 5173  # already in the Supabase Auth redirect allowlist (http://localhost:5173/**)
URL = f"http://localhost:{PORT}"
CONFIG_RELPATH = Path("config/agrishield.env")
PATH_KEYS = (
    "GEE_SERVICE_ACCOUNT_KEY",
    "RF_SEVERITY_MODEL",
    "RF_SEVERITY_REPORT",
    "ML_PREVIEW_REPORT",
    "WEB_DIST_DIR",
)
THREADS = 8
TITLE = "AgriShield AI - close this window to stop"
NO_DATABASE = "Internet connection or database not reachable - check the internet and start AgriShield again."


class StartupError(Exception):
    """A problem the person at the computer can fix; shown as a plain message, without a traceback."""


def install_dir() -> Path:
    """The install folder: AGRISHIELD_HOME, else the folder that holds runtime\\python.exe."""
    home = os.environ.get("AGRISHIELD_HOME")
    if home:
        return Path(home)
    return Path(sys.executable).resolve().parent.parent


def load_desktop_env(home: Path) -> dict[str, str]:
    """Read config\\agrishield.env into os.environ (it wins over the environment); make file paths absolute."""
    path = home / CONFIG_RELPATH
    if not path.is_file():
        raise StartupError(f"Settings file not found: {path}. Reinstall AgriShield AI (config is missing).")
    values = {k: v for k, v in dotenv_values(path, encoding="utf-8").items() if v is not None}
    for key in PATH_KEYS:
        if values.get(key):
            p = Path(values[key].replace("\\", "/"))
            values[key] = str(p if p.is_absolute() else (home / p))
    os.environ.update(values)
    return values


def _listening(host: str, port: int) -> bool:
    # Check IPv4 and IPv6 loopback: Node (the Vite dev server) may listen on [::1] only, which a bind test on
    # 127.0.0.1 would not notice, and the browser opens "localhost".
    for family, addr in ((socket.AF_INET, host), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                if s.connect_ex((addr, port)) == 0:
                    return True
        except OSError:
            continue
    return False


def port_state(host: str, port: int) -> Literal["free", "agrishield", "other"]:
    if not _listening(host, port):
        return "free"
    try:
        r = requests.get(f"http://{host}:{port}/healthz", timeout=2)
        if r.ok and r.json() == {"status": "ok"}:
            return "agrishield"
    except (requests.RequestException, ValueError):
        pass
    return "other"


def extend_idle_transaction_timeout(app: Flask) -> None:
    """Give this app's database sessions the job lease length as idle-in-transaction timeout.

    The app role has idle_in_transaction_session_timeout = 60 s (docs/07). The job worker keeps a read transaction
    open while it downloads Sentinel scenes from Earth Engine and calls the U-Net Space; from a laptop that easily
    takes longer than 60 s, and the database then kills the connection ("Unexpected processing error"). The
    setting is per session, so only this desktop process is affected.
    """
    timeout_s = app.config["SETTINGS"].job_lease_seconds
    with app.app_context():
        engine = db.engine

    @event.listens_for(engine, "connect")
    def _set_timeout(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET idle_in_transaction_session_timeout = '{int(timeout_s)}s'")
        cursor.close()
        dbapi_connection.commit()


def check_database(app: Flask) -> None:
    try:
        with app.app_context():
            db.session.execute(text("SELECT 1"))
            db.session.remove()
    except Exception as exc:  # any driver/network error means the same thing to the person at the computer
        raise StartupError(NO_DATABASE) from exc


def _set_title() -> None:
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW(TITLE)


def _open_browser_soon() -> None:
    timer = threading.Timer(2.0, webbrowser.open, [URL])
    timer.daemon = True
    timer.start()


def _pause() -> None:
    if sys.stdin is not None and sys.stdin.isatty():
        input("\nPress Enter to close this window.")


def main(argv: list[str] | None = None) -> int:
    _set_title()
    print("AgriShield AI is starting...")
    try:
        home = install_dir()
        load_desktop_env(home)
        state = port_state(HOST, PORT)
        if state == "agrishield":
            print(f"AgriShield AI is already running at {URL}")
            if not os.environ.get("AGRISHIELD_NO_BROWSER"):
                webbrowser.open(URL)
            return 0
        if state == "other":
            raise StartupError(
                f"Port {PORT} is used by another program (for example a development server). "
                "Close it and start AgriShield again."
            )
        app = create_app()
        register_web(app, Path(os.environ["WEB_DIST_DIR"]))
        extend_idle_transaction_timeout(app)
        print("Connecting to the database...")
        check_database(app)
    except StartupError as exc:
        print(f"\nCannot start AgriShield AI: {exc}")
        _pause()
        return 1
    except Exception:  # noqa: BLE001  (last resort: show the traceback instead of a closing window)
        print("\nCannot start AgriShield AI because of an unexpected error:")
        traceback.print_exc()
        _pause()
        return 1

    handle = embedded_worker.start(app)
    try:
        if not os.environ.get("AGRISHIELD_NO_BROWSER"):
            _open_browser_soon()
        print(f"AgriShield AI is running at {URL}")
        print("Keep this window open while you use the app. Close it to stop AgriShield AI.")
        waitress.serve(app, host=HOST, port=PORT, threads=THREADS)
    except KeyboardInterrupt:
        pass
    finally:
        embedded_worker.stop(handle)
    return 0
