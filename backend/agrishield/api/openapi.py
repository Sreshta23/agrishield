"""Build the OpenAPI 3.1 document from the route registry (single source of truth)."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from .contract import REGISTRY
from .schemas import ErrorEnvelope

STATUS_TEXT = {
    200: "OK",
    201: "Created",
    202: "Accepted",
    400: "Bad request",
    401: "Unauthenticated",
    403: "Forbidden",
    404: "Not found",
    409: "Conflict",
    413: "Payload too large",
    422: "Validation failed",
    429: "Rate limited",
    503: "Dependency unavailable",
}


def _name(model: type[BaseModel]) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", model.__name__).strip("_")


def _register(components: dict[str, Any], model: type[BaseModel], mode: str) -> dict[str, str]:
    schema = model.model_json_schema(ref_template="#/components/schemas/{model}", mode=mode)  # type: ignore[arg-type]
    for name, sub in schema.pop("$defs", {}).items():
        components.setdefault(name, sub)
    name = _name(model)
    components.setdefault(name, schema)
    return {"$ref": f"#/components/schemas/{name}"}


def build_openapi() -> dict[str, Any]:
    components: dict[str, Any] = {}
    error_ref = _register(components, ErrorEnvelope, "serialization")
    paths: dict[str, dict[str, Any]] = {}
    for spec in sorted(REGISTRY, key=lambda r: (r.path, r.method)):
        path = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", spec.path)
        params = []
        for conv, name in re.findall(r"<(?:(\w+):)?(\w+)>", spec.path):
            params.append(
                {
                    "name": name,
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "format": "uuid"} if conv == "uuid" else {"type": "string"},
                }
            )
        if spec.query is not None:
            qschema = spec.query.model_json_schema()
            for name, prop in qschema.get("properties", {}).items():
                params.append(
                    {
                        "name": name,
                        "in": "query",
                        "required": name in qschema.get("required", []),
                        "schema": prop,
                    }
                )
        if spec.auth:
            params.append(
                {
                    "name": "X-Org-Id",
                    "in": "header",
                    "required": False,
                    "schema": {"type": "string", "format": "uuid"},
                    "description": "Organization context; required when the caller belongs to several.",
                }
            )
        if spec.idempotency:
            params.append(
                {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": spec.idempotency == "required",
                    "schema": {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{8,128}$"},
                }
            )
        op: dict[str, Any] = {
            "operationId": f"{spec.method}_{re.sub(r'[^A-Za-z0-9]+', '_', path).strip('_')}",
            "summary": spec.summary,
            "tags": [spec.tag],
            "parameters": params,
            "responses": {},
        }
        desc = spec.description
        if spec.roles:
            desc = (
                desc + "\n\n" if desc else ""
            ) + f"Roles: {', '.join(spec.roles)} (object-level checks apply)."
        if spec.extra.get("rate_limit"):
            desc = (desc + "\n\n" if desc else "") + f"Rate limit: {spec.extra['rate_limit']}."
        if desc:
            op["description"] = desc
        if spec.auth:
            op["security"] = [{"bearerAuth": []}]
        else:
            op["security"] = []
        if spec.body is not None:
            op["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": _register(components, spec.body, "validation")}},
            }
        if spec.multipart:
            op["requestBody"] = {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file"],
                            "properties": {"file": {"type": "string", "format": "binary"}},
                        }
                    }
                },
            }
        ok: dict[str, Any] = {"description": STATUS_TEXT.get(spec.status, "OK")}
        if spec.response is not None:
            ok["content"] = {
                "application/json": {"schema": _register(components, spec.response, "serialization")}
            }
        op["responses"][str(spec.status)] = ok
        if spec.idempotency == "required" and spec.status == 202:
            op["responses"]["200"] = {
                "description": "Idempotent replay (existing job)",
                **({"content": ok["content"]} if "content" in ok else {}),
            }
        codes = set(spec.errors) | ({401, 403} if spec.auth else set()) | {500}
        for code in sorted(codes):
            op["responses"][str(code)] = {
                "description": STATUS_TEXT.get(code, "Error"),
                "content": {"application/json": {"schema": error_ref}},
            }
        paths.setdefault(path, {})[spec.method] = op

    return {
        "openapi": "3.1.0",
        "info": {
            "title": "AgriShield AI API",
            "version": "1.0.0",
            "description": "Satellite crop-damage evidence for human claim review. AI assessments are decision "
            "support; only authorized reviewers decide claims. Errors use the envelope "
            "{error: {code, message, request_id, details?}}.",
        },
        "servers": [{"url": "/"}],
        "paths": paths,
        "components": {
            "schemas": dict(sorted(components.items())),
            "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}},
        },
    }
