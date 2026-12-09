"""Safe error envelope: {"error": {"code", "message", "details", "request_id"}}.

Responses never include stack traces, SQL, storage keys, tokens or secrets.
"""

from __future__ import annotations

import logging
from typing import Any

from flask import Flask, g, jsonify
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, OperationalError
from werkzeug.exceptions import HTTPException

log = logging.getLogger("agrishield.errors")


class ApiError(Exception):
    status = 400
    code = "bad_request"
    message = "The request could not be processed."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        details: Any = None,
        status: int | None = None,
    ):
        super().__init__(message or self.message)
        self.message = message or self.message
        self.code = code or self.code
        self.details = details
        if status is not None:
            self.status = status


class Unauthorized(ApiError):
    status, code, message = 401, "unauthorized", "Authentication is required."


class Forbidden(ApiError):
    status, code, message = 403, "forbidden", "You do not have permission to perform this action."


class NotFound(ApiError):
    status, code, message = 404, "not_found", "The requested resource was not found."


class Conflict(ApiError):
    status, code, message = 409, "conflict", "The request conflicts with the current state."


class ValidationFailed(ApiError):
    status, code, message = 422, "validation_error", "The request failed validation."


class ServiceUnavailable(ApiError):
    status, code, message = 503, "service_unavailable", "A dependency is temporarily unavailable."


def request_id() -> str | None:
    return getattr(g, "request_id", None)


def envelope(status: int, code: str, message: str, details: Any = None):
    body: dict[str, Any] = {"error": {"code": code, "message": message, "request_id": request_id()}}
    if details is not None:
        body["error"]["details"] = details
    return jsonify(body), status


def pydantic_details(exc: ValidationError) -> list[dict[str, Any]]:
    # Echo locations and messages only; never echo submitted values (may contain PII/secrets).
    return [
        {
            "loc": ".".join(str(p) for p in err.get("loc", ())),
            "msg": err.get("msg", "invalid"),
            "type": err.get("type"),
        }
        for err in exc.errors(include_url=False, include_input=False)
    ]


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(ApiError)
    def _api_error(exc: ApiError):
        return envelope(exc.status, exc.code, exc.message, exc.details)

    @app.errorhandler(ValidationError)
    def _validation(exc: ValidationError):
        return envelope(422, "validation_error", "The request failed validation.", pydantic_details(exc))

    @app.errorhandler(HTTPException)
    def _http(exc: HTTPException):
        status = exc.code or 500
        code = {
            404: "not_found",
            405: "method_not_allowed",
            413: "payload_too_large",
            415: "unsupported_media_type",
            429: "rate_limited",
        }.get(status, "http_error")
        message = "Too many requests; retry later." if status == 429 else (exc.description or exc.name)
        if status == 404:
            message = "The requested resource was not found."
        return envelope(status, code, message)

    @app.errorhandler(OperationalError)
    def _db_unavailable(exc: OperationalError):
        orig = getattr(exc, "orig", None)
        log.error(
            "database unavailable",
            extra={
                "error_type": type(orig or exc).__name__,
                "sqlstate": getattr(orig, "sqlstate", None),
                # The driver's message says why (pool limit, dropped connection, timeout). It holds no password.
                "detail": " ".join(str(orig or exc).split())[:240],
                "connection_invalidated": bool(getattr(exc, "connection_invalidated", False)),
            },
        )
        _rollback()
        return envelope(503, "service_unavailable", "The database is temporarily unavailable.")

    @app.errorhandler(DBAPIError)
    def _db_error(exc: DBAPIError):
        # Constraint violations that escaped service-level validation. Do not leak SQL/constraint text.
        log.warning(
            "database error", extra={"error_type": type(exc.orig).__name__ if exc.orig else "unknown"}
        )
        _rollback()
        sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
        if sqlstate in {"23505"}:
            return envelope(409, "conflict", "The request conflicts with an existing record.")
        if sqlstate in {"23503", "23514", "23502", "22P02", "P0001"}:
            return envelope(422, "constraint_violation", "The request violates a data integrity rule.")
        if sqlstate in {"40001", "40P01", "55P03", "57014"}:
            return envelope(503, "service_unavailable", "The request could not complete; retry later.")
        return envelope(500, "internal_error", "An unexpected error occurred.")

    @app.errorhandler(Exception)
    def _unexpected(exc: Exception):
        log.exception("unhandled error", extra={"error_type": type(exc).__name__})
        _rollback()
        return envelope(500, "internal_error", "An unexpected error occurred.")


def _rollback() -> None:
    from .extensions import db

    try:
        db.session.rollback()
    except Exception:  # noqa: BLE001 - best effort during error handling
        log.warning("rollback failed during error handling")
