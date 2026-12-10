"""The desktop package's settings file is generated from the Render settings, without owner credentials."""

import importlib.util
import os
from pathlib import Path

import pytest
from dotenv import dotenv_values

from agrishield.config import load_settings

spec = importlib.util.spec_from_file_location(
    "desktop_env", Path(__file__).resolve().parents[1] / "scripts" / "desktop_env.py"
)
desktop_env = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop_env)

RENDER = {
    "DATABASE_URL": "postgresql://agrishield_api.ref:pw%23x@pooler.example:5432/postgres?sslmode=require",
    "SUPABASE_URL": "https://ref.supabase.co",
    "SUPABASE_SERVICE_ROLE_KEY": "srv-secret-value",
    "AUTH_JWT_ISSUER": "https://ref.supabase.co/auth/v1",
    "AUTH_JWKS_URL": "https://ref.supabase.co/auth/v1/.well-known/jwks.json",
    "GEE_PROJECT": "p",
    "ML_PREVIEW_REMOTE_URL": "https://x.hf.space",
    "MIGRATION_DATABASE_URL": "postgresql://postgres:owner@h/db",
    "CORS_ALLOWED_ORIGINS": "https://agrishield-795i.onrender.com",
    "PUBLIC_API_BASE_URL": "https://agrishield-795i.onrender.com",
}


def test_no_owner_url():
    assert "MIGRATION_DATABASE_URL" not in desktop_env.build_env(RENDER)


def test_worker_is_started_by_the_launcher_not_by_env():
    assert "RUN_EMBEDDED_WORKER" not in desktop_env.build_env(RENDER)


def test_local_origin():
    e = desktop_env.build_env(RENDER)
    assert e["CORS_ALLOWED_ORIGINS"] == e["PUBLIC_API_BASE_URL"] == "http://localhost:5173"


def test_copied_and_fixed_values():
    e = desktop_env.build_env(RENDER)
    assert e["SUPABASE_SERVICE_ROLE_KEY"] == "srv-secret-value"
    assert e["APP_ENV"] == "demo" and e["IMAGERY_PROVIDER"] == "earthengine"
    assert e["GEE_SERVICE_ACCOUNT_KEY"] == "config/gee-key.json"
    assert e["RF_SEVERITY_MODEL"] == "models/rf-v1/rf_severity.joblib"
    assert e["ML_PREVIEW_REPORT"] == "models/unet-ssl4eo-v1/evaluation_report.json"
    assert e["WEB_DIST_DIR"] == "web" and e["DB_POOL_PRE_PING"] == "false"


def test_fresh_signing_secret():
    a = desktop_env.build_env(RENDER)["AUTH_DEV_SIGNING_SECRET"]
    b = desktop_env.build_env(RENDER)["AUTH_DEV_SIGNING_SECRET"]
    assert a != b and len(a) >= 32


def test_missing_key_fails():
    with pytest.raises(SystemExit, match="GEE_PROJECT"):
        desktop_env.build_env({k: v for k, v in RENDER.items() if k != "GEE_PROJECT"})


def test_written_file_round_trips(tmp_path):
    values = {**desktop_env.build_env(RENDER), "X_WITH_HASH": "a #b c", "X_BACKSLASH": "C:\\a\\b"}
    dest = tmp_path / "config" / "agrishield.env"
    desktop_env.write_env(values, dest)
    assert dict(dotenv_values(dest, encoding="utf-8")) == values
    assert b"\r\n" not in dest.read_bytes()


def test_output_is_a_valid_demo_config(tmp_path, monkeypatch):
    pytest.importorskip("waitress")
    from agrishield_desktop import launcher

    desktop_env.write_env(desktop_env.build_env(RENDER), tmp_path / "config" / "agrishield.env")
    monkeypatch.setattr(launcher.os, "environ", {})
    launcher.load_desktop_env(tmp_path)
    s = load_settings(dict(os.environ))
    assert s.app_env == "demo" and s.allows_dev_login and s.allows_experimental_models
    assert s.imagery_provider == "earthengine" and s.storage_backend == "supabase"
    assert s.ml_preview_remote_url == "https://x.hf.space"
    assert Path(s.gee_service_account_key) == tmp_path / "config" / "gee-key.json"
    assert Path(os.environ["WEB_DIST_DIR"]) == tmp_path / "web"


def test_cli_never_prints_values(tmp_path, capsys):
    src = tmp_path / ".env.render"
    src.write_text("".join(f"{k}={v}\n" for k, v in RENDER.items()), encoding="utf-8")
    dest = tmp_path / "out" / "agrishield.env"
    assert desktop_env.main([str(src), str(dest)]) == 0
    out = capsys.readouterr()
    for secret in ("srv-secret-value", "pw%23x", "owner"):
        assert secret not in out.out and secret not in out.err
    assert dotenv_values(dest)["SUPABASE_SERVICE_ROLE_KEY"] == "srv-secret-value"
