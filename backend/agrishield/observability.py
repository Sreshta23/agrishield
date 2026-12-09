"""Structured JSON logging with redaction and request correlation IDs."""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from flask import Flask, g, has_request_context, request

REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
SENSITIVE_KEYS = re.compile(
    r"(pass(word)?|secret|token|authorization|api[_-]?key|service[_-]?role|signature|cookie|"
    r"signed[_-]?url|jwt|credential|email|phone|display_name|farmer_name)",
    re.IGNORECASE,
)
# Patterns redacted from free text: bearer tokens, JWTs, URL credentials, signed URL tokens.
TEXT_PATTERNS = [
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)(postgres(?:ql)?(?:\+\w+)?://[^:/\s]+):[^@\s]+@"), r"\1:[REDACTED]@"),
    (re.compile(r"(?i)([?&](?:token|sig|signature|X-Amz-Signature|apikey)=)[^&\s]+"), r"\1[REDACTED]"),
]
STANDARD_ATTRS = set(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {"message", "asctime"}


def redact_text(value: str) -> str:
    for pattern, repl in TEXT_PATTERNS:
        value = pattern.sub(repl, value)
    return value


def redact(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        return {
            k: ("[REDACTED]" if SENSITIVE_KEYS.search(str(k)) else redact(v, depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v, depth + 1) for v in value[:50]]
    if isinstance(value, str):
        return redact_text(value)[:2000]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_text(record.getMessage()),
        }
        if has_request_context():
            payload["request_id"] = getattr(g, "request_id", None)
        extras = {k: v for k, v in record.__dict__.items() if k not in STANDARD_ATTRS}
        if extras:
            payload.update(redact(extras))
        if record.exc_info:
            # Exception type + redacted message only; tracebacks can contain local variables/SQL params.
            exc_type, exc, _ = record.exc_info
            payload["exc_type"] = exc_type.__name__ if exc_type else None
            payload["exc"] = redact_text(str(exc))[:500]
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    # SQLAlchemy echo/param logging stays off: parameters may contain PII.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def new_request_id() -> str:
    return uuid.uuid4().hex


def init_request_context(app: Flask) -> None:
    access_log = logging.getLogger("agrishield.access")

    @app.before_request
    def _start() -> None:
        incoming = request.headers.get("X-Request-ID", "")
        g.request_id = incoming if REQUEST_ID_RE.match(incoming) else new_request_id()
        g.started = time.perf_counter()

    @app.after_request
    def _finish(response):
        response.headers["X-Request-ID"] = getattr(g, "request_id", "")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-site")
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        if app.config["SETTINGS"].is_production_like:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        principal = getattr(g, "principal", None)
        access_log.info(
            "request",
            extra={
                "method": request.method,
                # url_rule avoids logging raw paths with query strings (signed tokens, filters).
                "route": request.url_rule.rule if request.url_rule else "unmatched",
                "status": response.status_code,
                "duration_ms": round(
                    (time.perf_counter() - getattr(g, "started", time.perf_counter())) * 1000, 1
                ),
                "actor": str(principal.profile_id) if principal else None,
            },
        )
        return response
