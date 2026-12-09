"""Private object storage. PostgreSQL stores references (bucket, key, sha256, size, media type)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import requests

from ..config import Settings

SAFE_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,500}$")


class StorageError(Exception):
    def __init__(self, message: str, *, transient: bool = False):
        super().__init__(message)
        self.transient = transient


class SignedUrlInvalid(Exception):
    pass


def check_key(key: str) -> str:
    if not SAFE_KEY.match(key) or ".." in key or "//" in key:
        raise StorageError("unsafe object key")
    return key


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ObjectStore(Protocol):
    bucket: str

    def put(self, key: str, data: bytes, content_type: str) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...
    def exists(self, key: str) -> bool: ...
    def signed_download_url(self, key: str, ttl_seconds: int, filename: str, content_type: str) -> str: ...


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class LocalObjectStore:
    """Filesystem store for local development and tests only (refused in staging/production)."""

    def __init__(self, root: str, bucket: str, signing_secret: str, public_base_url: str):
        self.root = Path(root).resolve()
        self.bucket = bucket
        self._secret = signing_secret.encode()
        self._base = public_base_url.rstrip("/")

    def _path(self, key: str) -> Path:
        path = (self.root / self.bucket / check_key(key)).resolve()
        if self.root not in path.parents:
            raise StorageError("unsafe object key")
        return path

    def put(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as exc:
            raise StorageError("object not found") from exc

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def signed_download_url(self, key: str, ttl_seconds: int, filename: str, content_type: str) -> str:
        return f"{self._base}/api/v1/storage/local/{self.sign(key, ttl_seconds, filename, content_type)}"

    def sign(
        self, key: str, ttl_seconds: int, filename: str, content_type: str, now: float | None = None
    ) -> str:
        payload = {
            "b": self.bucket,
            "k": check_key(key),
            "e": int((now or time.time()) + ttl_seconds),
            "f": filename,
            "t": content_type,
        }
        body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
        sig = _b64(hmac.new(self._secret, body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}"

    def verify(self, token: str, now: float | None = None) -> dict:
        try:
            body, sig = token.split(".", 1)
            expected = _b64(hmac.new(self._secret, body.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(sig, expected):
                raise SignedUrlInvalid("bad signature")
            payload = json.loads(_unb64(body))
        except (ValueError, json.JSONDecodeError) as exc:
            raise SignedUrlInvalid("malformed") from exc
        if payload.get("b") != self.bucket:
            raise SignedUrlInvalid("wrong bucket")
        if int(payload["e"]) < (now or time.time()):
            raise SignedUrlInvalid("expired")
        return payload


class SupabaseObjectStore:
    """Supabase Storage via its REST API using the server-side service key (never sent to browsers)."""

    def __init__(
        self,
        supabase_url: str,
        service_key: str,
        bucket: str,
        timeout: float = 30,
        session: requests.Session | None = None,
    ):
        self.base = f"{supabase_url.rstrip('/')}/storage/v1"
        self.bucket = bucket
        self._key = service_key
        self._timeout = timeout
        self._http = session or requests.Session()

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._key}", "apikey": self._key}
        headers.update(extra or {})
        return headers

    def _obj(self, key: str) -> str:
        return f"{quote(self.bucket)}/{quote(check_key(key))}"

    def _check(self, resp: requests.Response, action: str) -> requests.Response:
        if resp.status_code >= 500 or resp.status_code == 429:
            raise StorageError(f"storage {action} failed ({resp.status_code})", transient=True)
        if resp.status_code == 404 or (resp.status_code == 400 and "not found" in resp.text.lower()):
            raise StorageError("object not found")
        if resp.status_code >= 400:
            raise StorageError(f"storage {action} rejected ({resp.status_code})")
        return resp

    def _request(self, method: str, url: str, action: str, **kwargs) -> requests.Response:
        try:
            resp = self._http.request(method, url, timeout=self._timeout, **kwargs)
        except requests.RequestException as exc:
            raise StorageError(f"storage {action} unreachable", transient=True) from exc
        return self._check(resp, action)

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self._request(
            "POST",
            f"{self.base}/object/{self._obj(key)}",
            "upload",
            data=data,
            headers=self._headers(
                {"Content-Type": content_type, "x-upsert": "true", "cache-control": "no-store"}
            ),
        )

    def get(self, key: str) -> bytes:
        return self._request(
            "GET", f"{self.base}/object/authenticated/{self._obj(key)}", "download", headers=self._headers()
        ).content

    def delete(self, key: str) -> None:
        try:
            self._request(
                "DELETE",
                f"{self.base}/object/{quote(self.bucket)}",
                "delete",
                json={"prefixes": [check_key(key)]},
                headers=self._headers(),
            )
        except StorageError as exc:
            if "not found" not in str(exc):
                raise

    def exists(self, key: str) -> bool:
        try:
            self._request(
                "HEAD", f"{self.base}/object/authenticated/{self._obj(key)}", "head", headers=self._headers()
            )
            return True
        except StorageError as exc:
            if "not found" in str(exc) or "rejected" in str(exc):
                return False
            raise

    def signed_download_url(self, key: str, ttl_seconds: int, filename: str, content_type: str) -> str:
        resp = self._request(
            "POST",
            f"{self.base}/object/sign/{self._obj(key)}",
            "sign",
            json={"expiresIn": int(ttl_seconds)},
            headers=self._headers(),
        )
        signed = resp.json().get("signedURL") or resp.json().get("signedUrl")
        if not signed:
            raise StorageError("storage sign response missing URL")
        sep = "&" if "?" in signed else "?"
        return f"{self.base}{signed}{sep}download={quote(filename)}"


def build_store(settings: Settings) -> ObjectStore:
    if settings.storage_backend == "supabase":
        if not (settings.supabase_url and settings.supabase_service_role_key):
            raise StorageError("supabase storage is not configured")
        return SupabaseObjectStore(
            settings.supabase_url, settings.supabase_service_role_key, settings.storage_bucket
        )
    if settings.is_production_like:
        raise StorageError("local storage is not allowed in staging/production")
    if not settings.storage_signing_secret:
        raise StorageError("STORAGE_SIGNING_SECRET is required for local storage")
    return LocalObjectStore(
        settings.storage_local_root,
        settings.storage_bucket,
        settings.storage_signing_secret,
        settings.public_api_base_url,
    )


def current_store() -> ObjectStore:
    """Object store bound to the current Flask app (tests may replace ``app.extensions['object_store']``)."""
    from flask import current_app

    store = current_app.extensions.get("object_store")
    if store is None:
        store = build_store(current_app.config["SETTINGS"])
        current_app.extensions["object_store"] = store
    return store
