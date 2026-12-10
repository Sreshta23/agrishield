"""Desktop package: the built website is served by the same Flask app (same origin as /api).

The blueprint lives in the separate ``agrishield_desktop`` package and is attached only by the desktop launcher;
the normal ``create_app()`` (Render, local dev) never serves the website.
"""

from pathlib import Path

import pytest

from agrishield import create_app
from agrishield.config import load_settings
from agrishield_desktop.web import register_web

ENV = {
    "APP_ENV": "development",
    "DATABASE_URL": "postgresql://u:p@127.0.0.1:1/agrishield",
    "AUTH_DEV_LOGIN_ENABLED": "true",
    "AUTH_DEV_SIGNING_SECRET": "d" * 40,
    "STORAGE_BACKEND": "local",
    "STORAGE_SIGNING_SECRET": "storage-signing-secret-for-tests",
    "LOG_LEVEL": "WARNING",
}


@pytest.fixture()
def install(tmp_path: Path) -> Path:
    """An install folder: web/ (the built site) next to config/ (secrets)."""
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>AgriShield AI</title>", encoding="utf-8")
    (web / "assets" / "app-abc.js").write_text("console.log('app')", encoding="utf-8")
    (web / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "agrishield.env").write_text("SECRET=leak\n", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def app_without_web(tmp_path: Path):
    return create_app(load_settings({**ENV, "STORAGE_LOCAL_ROOT": str(tmp_path / "objects")}))


@pytest.fixture()
def web_client(install: Path):
    app = create_app(load_settings({**ENV, "STORAGE_LOCAL_ROOT": str(install / "objects")}))
    register_web(app, install / "web")
    return app.test_client()


def test_root_serves_index(web_client):
    r = web_client.get("/")
    assert r.status_code == 200 and b"AgriShield AI" in r.data


def test_deep_link_serves_index(web_client):
    r = web_client.get("/claims/123")
    assert r.status_code == 200 and b"AgriShield AI" in r.data


def test_asset_served_with_long_cache(web_client):
    r = web_client.get("/assets/app-abc.js")
    assert r.status_code == 200 and b"console.log" in r.data
    assert "immutable" in r.headers["Cache-Control"]


def test_index_not_cached(web_client):
    assert web_client.get("/").headers["Cache-Control"] == "no-cache"


def test_unknown_api_path_stays_json_404(web_client):
    r = web_client.get("/api/v1/does-not-exist")
    assert r.status_code == 404 and r.is_json


def test_healthz_still_api(web_client):
    assert web_client.get("/healthz").get_json() == {"status": "ok"}


@pytest.mark.parametrize(
    "path",
    [
        "/..%2fconfig%2fagrishield.env",
        "/%2e%2e/config/agrishield.env",
        "/assets/..%2f..%2fconfig%2fagrishield.env",
        "/../config/agrishield.env",
        "/assets/../../config/agrishield.env",
        "/..\\config\\agrishield.env",
    ],
)
def test_traversal_never_leaks(web_client, path):
    assert b"leak" not in web_client.get(path).data


def test_html_csp_allows_app(web_client):
    csp = web_client.get("/").headers["Content-Security-Policy"]
    for part in (
        "script-src 'self'",
        "connect-src 'self' https://*.supabase.co",
        "img-src 'self' data: blob: https:",
        "frame-ancestors 'none'",
    ):
        assert part in csp


def test_api_csp_unchanged(web_client):
    csp = web_client.get("/healthz").headers["Content-Security-Policy"]
    assert csp == "default-src 'none'; frame-ancestors 'none'"


def test_plain_app_unchanged(app_without_web):
    assert app_without_web.test_client().get("/").status_code == 404


def test_missing_index_is_error(tmp_path, app_without_web):
    with pytest.raises(ValueError, match=r"index.html"):
        register_web(app_without_web, tmp_path)
