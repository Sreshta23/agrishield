"""Route contract decorator: authentication, validation, serialization, rate limits and OpenAPI.

Every API route is declared through ``endpoint`` so the published OpenAPI document is generated
from the same metadata that enforces behavior (contract == implementation).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import wraps
from typing import Any

from flask import Blueprint, Response, jsonify, request
from pydantic import BaseModel, ValidationError

from ..auth.principal import authenticate
from ..errors import ApiError, ValidationFailed, pydantic_details
from ..extensions import limiter


@dataclass
class RouteSpec:
    method: str
    path: str
    summary: str
    tag: str
    auth: bool
    roles: tuple[str, ...]
    body: type[BaseModel] | None
    query: type[BaseModel] | None
    response: type[BaseModel] | None
    status: int
    idempotency: str | None  # None | "optional" | "required"
    multipart: bool
    errors: tuple[int, ...]
    description: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


REGISTRY: list[RouteSpec] = []


def _validate(model: type[BaseModel], data: Any) -> BaseModel:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ValidationFailed(details=pydantic_details(exc)) from exc


def endpoint(
    bp: Blueprint,
    rule: str,
    method: str,
    *,
    summary: str,
    tag: str,
    body: type[BaseModel] | None = None,
    query: type[BaseModel] | None = None,
    response: type[BaseModel] | None = None,
    status: int = 200,
    auth: bool = True,
    allow_inactive: bool = False,
    roles: tuple[str, ...] = (),
    idempotency: str | None = None,
    multipart: bool = False,
    limit: str | None = None,
    errors: tuple[int, ...] = (),
    description: str = "",
) -> Callable:
    def decorator(fn: Callable) -> Callable:
        @wraps(fn)
        def view(**kwargs: Any):
            if auth:
                authenticate(allow_inactive=allow_inactive)
            if idempotency == "required":
                key = request.headers.get("Idempotency-Key", "")
                if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,128}", key):
                    raise ApiError(
                        "Idempotency-Key header (8-128 safe characters) is required.",
                        code="idempotency_key_required",
                        status=400,
                    )
            if body is not None:
                payload = request.get_json(silent=True)
                if payload is None:
                    raise ApiError("Expected a JSON request body.", code="invalid_json", status=400)
                kwargs["body"] = _validate(body, payload)
            if query is not None:
                kwargs["query"] = _validate(query, request.args.to_dict())
            result = fn(**kwargs)
            return _to_response(result, status)

        if limit:
            view = limiter.limit(limit)(view)
        bp.add_url_rule(rule, endpoint=fn.__name__, view_func=view, methods=[method])
        prefix = bp.url_prefix or ""
        REGISTRY.append(
            RouteSpec(
                method=method.lower(),
                path=prefix + rule,
                summary=summary,
                tag=tag,
                auth=auth,
                roles=roles,
                body=body,
                query=query,
                response=response,
                status=status,
                idempotency=idempotency,
                multipart=multipart,
                errors=errors,
                description=description,
                extra={"rate_limit": limit} if limit else {},
            )
        )
        return view

    return decorator


def _to_response(result: Any, default_status: int) -> Response:
    if isinstance(result, Response):
        return result
    status, headers = default_status, {}
    if isinstance(result, tuple):
        result, status, *rest = result
        headers = rest[0] if rest else {}
    if isinstance(result, BaseModel):
        result = result.model_dump(mode="json")
    resp = jsonify(result) if result is not None else Response(status=status)
    resp.status_code = status
    for k, v in headers.items():
        resp.headers[k] = v
    return resp
