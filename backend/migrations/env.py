"""Alembic environment for AgriShield (PostgreSQL only).

Uses MIGRATION_DATABASE_URL (schema owner) when set, otherwise the app's DATABASE_URL.
Each migration runs in its own transaction (PostgreSQL supports transactional DDL).
"""

import logging
import os
from logging.config import fileConfig

from alembic import context
from flask import current_app
from sqlalchemy import create_engine

from agrishield.config import normalize_database_url

config = context.config
if config.config_file_name and os.environ.get("ALEMBIC_SKIP_LOGGING_CONFIG") != "1":
    fileConfig(config.config_file_name)
logger = logging.getLogger("alembic.env")

target_metadata = current_app.extensions["migrate"].db.metadata


def _url() -> str:
    settings = current_app.config["SETTINGS"]
    url = settings.migration_database_url or settings.database_url
    return normalize_database_url(url)


def include_object(obj, name, type_, reflected, compare_to):
    # Supabase/shim objects (auth schema, storage, etc.) are not managed here.
    return not (type_ == "table" and getattr(obj, "schema", None) not in (None, "public"))


def run_migrations_offline():
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        include_object=include_object,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    engine = create_engine(_url(), connect_args={"application_name": "agrishield-migrations"})
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
            compare_type=True,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
