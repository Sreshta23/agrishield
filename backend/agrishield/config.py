"""Environment-driven configuration with fail-closed production guards.

Only PostgreSQL URLs are accepted. There is no SQLite fallback in any environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

# demo: a public demonstration deployment. Hardened like production (TLS, CORS allowlist, private storage, real
# imagery) but keeps the one-click demo roles and runs the experimental models, labelled as not evidence.
VALID_ENVS = {"development", "test", "staging", "production", "demo"}
POSTGRES_SCHEMES = {"postgresql", "postgresql+psycopg", "postgres"}


class ConfigError(RuntimeError):
    """Raised when configuration is missing or unsafe. Message never includes secret values."""


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(env: dict[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer") from exc


def normalize_database_url(url: str, var_name: str = "DATABASE_URL") -> str:
    """Validate that ``url`` is PostgreSQL and force the psycopg (v3) driver."""
    if not url:
        raise ConfigError(f"{var_name} is required and must be a PostgreSQL URL")
    scheme = urlsplit(url).scheme
    if scheme not in POSTGRES_SCHEMES:
        # Do not echo the URL: it may contain a password.
        raise ConfigError(
            f"{var_name} must use a PostgreSQL scheme (got '{scheme}'); only PostgreSQL is supported"
        )
    if scheme in {"postgresql", "postgres"}:
        url = "postgresql+psycopg" + url[len(scheme) :]
    return url


def _sslmode(url: str) -> str | None:
    values = parse_qs(urlsplit(url).query).get("sslmode")
    return values[0] if values else None


@dataclass(frozen=True)
class Settings:
    app_env: str
    log_level: str
    database_url: str
    migration_database_url: str | None
    db_pooler_mode: str
    db_pool_size: int
    db_max_overflow: int
    db_pool_timeout: int
    db_connect_timeout: int
    db_statement_timeout_ms: int
    db_pool_pre_ping: bool
    db_pool_recycle_seconds: int
    db_pool_idle_ping_seconds: int
    signup_org_slug: str | None
    jwt_issuer: str | None
    jwt_audience: str
    jwks_url: str | None
    jwt_hs256_secret: str | None
    dev_login_enabled: bool
    dev_signing_secret: str | None
    cors_origins: list[str]
    public_api_base_url: str
    ratelimit_storage_uri: str
    ratelimit_default: str
    storage_backend: str
    storage_local_root: str
    storage_signing_secret: str | None
    supabase_url: str | None
    supabase_service_role_key: str | None = field(repr=False)
    storage_bucket: str = "agrishield-private"
    signed_url_ttl_seconds: int = 300
    upload_max_bytes: int = 50 * 1024 * 1024
    imagery_provider: str = "fixture"
    damage_model: str = "spectral-baseline"
    job_max_attempts: int = 4
    job_lease_seconds: int = 600
    worker_poll_seconds: int = 2
    trusted_proxy_count: int = 0
    code_version: str = "dev"
    # Local development only: an unapproved model shown as a separate, labelled comparison layer.
    ml_preview_checkpoint: str | None = None
    ml_preview_report: str | None = None
    # The same preview model served by a Hugging Face Space (no torch on this host).
    ml_preview_remote_url: str | None = None
    # Random Forest severity classifier (bundle + its evaluation report; see ml/train_rf.py).
    rf_severity_model: str | None = None
    rf_severity_report: str | None = None
    # Google Earth Engine (IMAGERY_PROVIDER=earthengine): Cloud project and optional service-account key file.
    gee_project: str | None = None
    gee_service_account_key: str | None = field(default=None, repr=False)

    DEV_ISSUER = "agrishield-dev-login"

    @property
    def is_production_like(self) -> bool:
        """Hardened deployment: TLS to the database, CORS allowlist, private storage, HSTS."""
        return self.app_env in {"staging", "production", "demo"}

    @property
    def allows_dev_login(self) -> bool:
        """The one-click demo roles: local development, tests and the public demo only."""
        return self.dev_login_enabled and self.app_env in {"development", "test", "demo"}

    @property
    def allows_experimental_models(self) -> bool:
        """Unapproved models (RF severity, U-Net preview) shown as experimental evidence, never as the decision."""
        return self.app_env in {"development", "demo"}

    def __repr__(self) -> str:  # never print secrets
        return f"Settings(app_env={self.app_env!r}, storage_backend={self.storage_backend!r})"


def load_settings(env: dict[str, str] | None = None) -> Settings:
    # Values pasted into hosting dashboards often carry stray spaces or a trailing newline; a newline in a
    # key would break HTTP headers (and requests would echo the key in its error). Trim every value once.
    env = {k: v.strip() if isinstance(v, str) else v for k, v in (os.environ if env is None else env).items()}
    app_env = env.get("APP_ENV", "development").strip().lower()
    if app_env not in VALID_ENVS:
        raise ConfigError(f"APP_ENV must be one of {sorted(VALID_ENVS)}")

    database_url = normalize_database_url(env.get("DATABASE_URL", ""))
    migration_url = env.get("MIGRATION_DATABASE_URL") or None
    if migration_url:
        migration_url = normalize_database_url(migration_url, "MIGRATION_DATABASE_URL")

    pooler_mode = env.get("DB_POOLER_MODE", "session").strip().lower()
    if pooler_mode not in {"session", "transaction"}:
        raise ConfigError("DB_POOLER_MODE must be 'session' or 'transaction'")

    storage_backend = env.get("STORAGE_BACKEND", "local").strip().lower()
    if storage_backend not in {"local", "supabase"}:
        raise ConfigError("STORAGE_BACKEND must be 'local' or 'supabase'")

    settings = Settings(
        app_env=app_env,
        log_level=env.get("LOG_LEVEL", "INFO").upper(),
        database_url=database_url,
        migration_database_url=migration_url,
        db_pooler_mode=pooler_mode,
        db_pool_size=_int(env, "DB_POOL_SIZE", 5),
        db_max_overflow=_int(env, "DB_MAX_OVERFLOW", 5),
        db_pool_timeout=_int(env, "DB_POOL_TIMEOUT_SECONDS", 10),
        db_connect_timeout=_int(env, "DB_CONNECT_TIMEOUT_SECONDS", 10),
        db_statement_timeout_ms=_int(env, "DB_STATEMENT_TIMEOUT_MS", 15000),
        # Pre-ping costs one database round trip per request. On a distant database, turn it off and
        # recycle connections sooner instead.
        db_pool_pre_ping=_bool(env.get("DB_POOL_PRE_PING", "true")),
        db_pool_recycle_seconds=_int(env, "DB_POOL_RECYCLE_SECONDS", 1800),
        # With pre-ping off, still test a pooled connection that sat idle this long before reusing it, so a
        # connection the pooler dropped (restart, idle timeout) is replaced instead of failing a request.
        db_pool_idle_ping_seconds=_int(env, "DB_POOL_IDLE_PING_SECONDS", 30),
        # Organisation that self sign-up access requests go to (defaults to the only organisation, if one).
        signup_org_slug=(env.get("SIGNUP_ORG_SLUG") or "").strip() or None,
        jwt_issuer=env.get("AUTH_JWT_ISSUER") or None,
        jwt_audience=env.get("AUTH_JWT_AUDIENCE", "authenticated"),
        jwks_url=env.get("AUTH_JWKS_URL") or None,
        jwt_hs256_secret=env.get("AUTH_JWT_HS256_SECRET") or None,
        dev_login_enabled=_bool(env.get("AUTH_DEV_LOGIN_ENABLED")),
        dev_signing_secret=env.get("AUTH_DEV_SIGNING_SECRET") or None,
        cors_origins=[o.strip() for o in env.get("CORS_ALLOWED_ORIGINS", "").split(",") if o.strip()],
        public_api_base_url=env.get("PUBLIC_API_BASE_URL", "http://localhost:5000").rstrip("/"),
        ratelimit_storage_uri=env.get("RATELIMIT_STORAGE_URI", "memory://"),
        ratelimit_default=env.get("RATELIMIT_DEFAULT", "300/minute"),
        storage_backend=storage_backend,
        storage_local_root=env.get("STORAGE_LOCAL_ROOT", ".local/objects"),
        storage_signing_secret=env.get("STORAGE_SIGNING_SECRET") or None,
        supabase_url=(env.get("SUPABASE_URL") or "").rstrip("/") or None,
        supabase_service_role_key=env.get("SUPABASE_SERVICE_ROLE_KEY") or None,
        storage_bucket=env.get("STORAGE_BUCKET", "agrishield-private"),
        signed_url_ttl_seconds=_int(env, "SIGNED_URL_TTL_SECONDS", 300),
        upload_max_bytes=_int(env, "UPLOAD_MAX_BYTES", 50 * 1024 * 1024),
        imagery_provider=env.get("IMAGERY_PROVIDER", "fixture").strip().lower(),
        damage_model=env.get("DAMAGE_MODEL", "spectral-baseline").strip().lower(),
        job_max_attempts=_int(env, "JOB_MAX_ATTEMPTS", 4),
        job_lease_seconds=_int(env, "JOB_LEASE_SECONDS", 600),
        worker_poll_seconds=_int(env, "WORKER_POLL_SECONDS", 2),
        trusted_proxy_count=_int(env, "TRUSTED_PROXY_COUNT", 0),
        code_version=env.get("CODE_VERSION", "dev")[:64],
        ml_preview_checkpoint=(env.get("ML_PREVIEW_CHECKPOINT") or "").strip() or None,
        ml_preview_report=(env.get("ML_PREVIEW_REPORT") or "").strip() or None,
        ml_preview_remote_url=(env.get("ML_PREVIEW_REMOTE_URL") or "").strip().rstrip("/") or None,
        rf_severity_model=(env.get("RF_SEVERITY_MODEL") or "").strip() or None,
        rf_severity_report=(env.get("RF_SEVERITY_REPORT") or "").strip() or None,
        gee_project=(env.get("GEE_PROJECT") or "").strip() or None,
        gee_service_account_key=(env.get("GEE_SERVICE_ACCOUNT_KEY") or "").strip() or None,
    )
    validate_settings(settings)
    return settings


def validate_settings(s: Settings) -> None:
    if not 30 <= s.signed_url_ttl_seconds <= 900:
        raise ConfigError("SIGNED_URL_TTL_SECONDS must be between 30 and 900")
    if s.upload_max_bytes <= 0 or s.upload_max_bytes > 500 * 1024 * 1024:
        raise ConfigError("UPLOAD_MAX_BYTES must be between 1 byte and 500 MiB")
    if s.dev_login_enabled and not s.dev_signing_secret:
        raise ConfigError("AUTH_DEV_SIGNING_SECRET is required when AUTH_DEV_LOGIN_ENABLED=true")
    if s.dev_signing_secret and len(s.dev_signing_secret) < 32:
        raise ConfigError("AUTH_DEV_SIGNING_SECRET must be at least 32 characters")
    if s.storage_backend == "local" and not s.storage_signing_secret:
        raise ConfigError("STORAGE_SIGNING_SECRET is required for the local storage backend")
    if s.storage_backend == "supabase" and not (s.supabase_url and s.supabase_service_role_key):
        raise ConfigError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required for supabase storage")
    if not (s.jwt_issuer and (s.jwks_url or s.jwt_hs256_secret)) and not s.dev_login_enabled:
        raise ConfigError(
            "Configure AUTH_JWT_ISSUER with AUTH_JWKS_URL or AUTH_JWT_HS256_SECRET (or enable dev login locally)"
        )

    if s.ml_preview_checkpoint and s.ml_preview_remote_url:
        raise ConfigError("Set ML_PREVIEW_CHECKPOINT (local) or ML_PREVIEW_REMOTE_URL (Space), not both")
    preview_source = s.ml_preview_checkpoint or s.ml_preview_remote_url
    if bool(preview_source) != bool(s.ml_preview_report):
        raise ConfigError(
            "ML_PREVIEW_CHECKPOINT or ML_PREVIEW_REMOTE_URL and ML_PREVIEW_REPORT must be set together"
        )
    if s.ml_preview_remote_url and not s.ml_preview_remote_url.startswith("https://"):
        raise ConfigError("ML_PREVIEW_REMOTE_URL must use https")
    if preview_source and not s.allows_experimental_models:
        raise ConfigError(
            "The experimental ML preview layer is only allowed with APP_ENV=development or demo"
        )
    if s.imagery_provider not in {"fixture", "earthengine"}:
        raise ConfigError("IMAGERY_PROVIDER must be 'fixture' or 'earthengine'")
    if s.imagery_provider == "earthengine" and not s.gee_project:
        raise ConfigError("GEE_PROJECT (an Earth Engine-enabled Google Cloud project id) is required")
    if bool(s.rf_severity_model) != bool(s.rf_severity_report):
        raise ConfigError("RF_SEVERITY_MODEL and RF_SEVERITY_REPORT must be set together")

    if s.is_production_like:
        if s.dev_login_enabled and not s.allows_dev_login:
            raise ConfigError("AUTH_DEV_LOGIN_ENABLED must be false in staging/production")
        if s.storage_backend == "local":
            raise ConfigError("Local object storage is not allowed in staging/production")
        for name, url in (
            ("DATABASE_URL", s.database_url),
            ("MIGRATION_DATABASE_URL", s.migration_database_url),
        ):
            if url and _sslmode(url) not in {"require", "verify-ca", "verify-full"}:
                raise ConfigError(
                    f"{name} must set sslmode=require|verify-ca|verify-full in staging/production"
                )
        if not s.cors_origins or any(o == "*" for o in s.cors_origins):
            raise ConfigError("CORS_ALLOWED_ORIGINS must be an explicit allowlist in staging/production")
        if s.imagery_provider == "fixture" and s.app_env in {"production", "demo"}:
            raise ConfigError("The synthetic fixture imagery provider is not allowed in production or demo")
