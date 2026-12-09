"""AgriShield AI Flask application factory."""

from __future__ import annotations

import os
import time

from flask import Flask
from flask_cors import CORS
from sqlalchemy import event
from sqlalchemy.exc import DisconnectionError
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Settings, load_settings
from .errors import register_error_handlers
from .extensions import db, limiter, migrate
from .observability import configure_logging, init_request_context


def engine_options(settings: Settings) -> dict:
    connect_args: dict = {
        "connect_timeout": settings.db_connect_timeout,
        "application_name": "agrishield-api",
    }
    if settings.db_pooler_mode == "transaction":
        # Supabase transaction pooler cannot keep server-side prepared statements across clients.
        connect_args["prepare_threshold"] = None
    else:
        # In session mode we can set the timeout per connection. In transaction mode it is set on the
        # database role instead (ALTER ROLE agrishield_api SET statement_timeout ...; see docs/11).
        connect_args["options"] = f"-c statement_timeout={settings.db_statement_timeout_ms}"
    return {
        "pool_pre_ping": settings.db_pool_pre_ping,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout,
        "pool_recycle": settings.db_pool_recycle_seconds,
        "connect_args": connect_args,
    }


def create_app(settings: Settings | None = None) -> Flask:
    if settings is None:
        _load_dotenv()
        settings = load_settings()
    configure_logging(settings.log_level)

    app = Flask(__name__)
    app.config["SETTINGS"] = settings
    app.config["SQLALCHEMY_DATABASE_URI"] = settings.database_url
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options(settings)
    app.config["MAX_CONTENT_LENGTH"] = settings.upload_max_bytes + 1024 * 1024  # multipart overhead
    app.config["JSON_SORT_KEYS"] = False
    app.config["RATELIMIT_STORAGE_URI"] = settings.ratelimit_storage_uri
    app.config["RATELIMIT_DEFAULT"] = settings.ratelimit_default
    app.config["RATELIMIT_ENABLED"] = (
        settings.app_env != "test" or os.environ.get("RATELIMIT_IN_TESTS") == "1"
    )

    if settings.trusted_proxy_count:
        n = settings.trusted_proxy_count
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n)  # type: ignore[method-assign]

    db.init_app(app)
    _install_idle_ping(app, settings)
    # Migrations run with the owner role (MIGRATION_DATABASE_URL) via migrations/env.py.
    migrate.init_app(app, db, directory=os.path.join(os.path.dirname(__file__), "..", "migrations"))
    limiter.init_app(app)
    if settings.cors_origins:
        CORS(
            app,
            resources={r"/api/*": {"origins": settings.cors_origins}},
            allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Org-Id", "X-Request-ID"],
            expose_headers=["X-Request-ID", "Retry-After"],
            supports_credentials=False,
            max_age=600,
        )

    init_request_context(app)
    register_error_handlers(app)

    from . import models  # noqa: F401  (register mappers)
    from .api import register_api
    from .cli import register_cli

    register_api(app)
    register_cli(app)
    return app


def _install_idle_ping(app: Flask, settings: Settings) -> None:
    """Ping a pooled connection before reuse if it sat idle for a while (only when full pre-ping is off).

    Busy connections are reused without a round trip; a connection that idled past the threshold is tested with
    ``SELECT 1`` and, if the server or pooler dropped it, SQLAlchemy discards it and opens a fresh one, so the
    request does not fail with "database unavailable".
    """
    threshold = settings.db_pool_idle_ping_seconds
    if settings.db_pool_pre_ping or threshold <= 0:
        return
    with app.app_context():
        engine = db.engine

    @event.listens_for(engine, "checkin")
    def _mark_idle(dbapi_connection, record):
        record.info["idle_since"] = time.monotonic()

    @event.listens_for(engine, "checkout")
    def _ping_if_idle(dbapi_connection, record, proxy):
        since = record.info.get("idle_since")
        if since is None or time.monotonic() - since < threshold:
            return
        try:
            cur = dbapi_connection.cursor()
            cur.execute("SELECT 1")
            cur.close()
            dbapi_connection.rollback()
        except Exception as exc:
            raise DisconnectionError("pooled connection was closed by the server") from exc


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover
        return
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"), override=False)
