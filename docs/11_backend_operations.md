# 11 — Flask Backend and Operations

## Database connection

- `DATABASE_URL` holds the runtime role `agrishield_api`, read from the server environment or a secret manager. `MIGRATION_DATABASE_URL` holds the owner and is used only by migrations.
- Only PostgreSQL URLs are accepted and normalized to `postgresql+psycopg`. Credentials are never logged or echoed in errors.
- TLS: staging and production refuse to start unless `sslmode=require` or `verify-full`. `verify-full` with the Supabase CA is recommended.
- Pooling: `pool_pre_ping`, `DB_POOL_SIZE` (5), `DB_MAX_OVERFLOW` (5), `DB_POOL_TIMEOUT_SECONDS` (10), `DB_CONNECT_TIMEOUT_SECONDS` (10).
- Statement timeout: 15 s, set on the role and, in session mode, per connection.
- Supabase pooler modes (`DB_POOLER_MODE`):
  - `session` (port 5432 on the pooler, or a direct connection): default; per-connection settings work.
  - `transaction` (port 6543): server-side prepared statements are disabled (`prepare_threshold=None`), and the role-level `statement_timeout` applies. Keep `DB_POOL_SIZE` × instances under the pooler's client limit.
- Enable the role's login on Supabase (client action):
  `ALTER ROLE agrishield_api LOGIN PASSWORD '<from secret manager>';`
  The role is created NOLOGIN by migration 0003, so no password ever exists in the repo.

## Transactions and failure

- One transaction per request. The error handlers roll back, so a request either commits completely or writes nothing.
- Tested:
  - a unique-violation race maps to 409 and rolls back, including the audit row;
  - a failure after flush rolls back the whole request;
  - a storage outage leaves no metadata row;
  - unexpected errors return a generic 500;
  - a database outage returns 503 with no host or credentials in the body.
- Retries are bounded and limited to transient, idempotent operations. Clients retry GETs and idempotent POSTs; the worker retries provider and storage errors with backoff. Nothing retries non-idempotent writes automatically.

## Health

- `/healthz`: process liveness, no dependencies.
- `/readyz`: `SELECT 1` and the alembic revision equals head. Returns 503 with `{"database":"unavailable"}` or `{"migrations":"pending"}` only.

## Processes

| Process | Command | Notes |
|---|---|---|
| API | `gunicorn -w 2 -k gthread --threads 8 'agrishield:create_app()'` (Linux; `uv sync --extra server`) | Set `TRUSTED_PROXY_COUNT` to the number of proxies in front, so client IPs (rate limits) are correct |
| Worker | `flask --app agrishield worker run` | Any number of replicas: `FOR UPDATE SKIP LOCKED`, leases (`JOB_LEASE_SECONDS` 600), max attempts (`JOB_MAX_ATTEMPTS` 4), backoff 30 s·2ⁿ⁻¹ (max 1 h). Graceful stop finishes the current job. |
| Retention | `flask --app agrishield retention sweep [--dry-run]` | Schedule daily (cron or platform scheduler) once retention periods are decided |
| Reconcile | `flask --app agrishield retention reconcile` | Weekly integrity check of stored objects vs. SHA-256 |

## Logging and observability

- Logs are JSON lines on stdout: `ts`, `level`, `logger`, `msg`, `request_id`, plus an access log with route template, status, duration and actor UUID. The access log never includes query strings, bodies or tokens.
- Redaction (unit-tested): bearer tokens, JWTs, DB URL passwords, signed-URL tokens and sensitive keys.
- Responses carry security headers: `nosniff`, `frame-ancestors 'none'`/`DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on the API, and HSTS in production-like environments.
- `/ops/job-health` reports queue counts, oldest queued age, retrying count, stale leases, and 24 h successes and failures by code. It contains no farmer data.

Suggested alerts (configured by the client in their monitoring tool):
- `/readyz` failing for more than 2 minutes;
- oldest queued job older than 15 minutes;
- `stale_leases > 0` for 10 minutes;
- failed jobs per hour above a threshold;
- a 5xx rate above 1 %.

## Large-table migrations

Migration 0004 creates indexes normally. On a production table with significant data, create them `CONCURRENTLY` in a maintenance window, outside a transaction (`op.get_context().autocommit_block()`). Rehearse every migration on staging with a restored copy first.
