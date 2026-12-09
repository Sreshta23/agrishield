"""Model files are fetched from the private bucket at build time and checked against their report."""

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "model_files", Path(__file__).resolve().parents[1] / "scripts" / "model_files.py"
)
model_files = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model_files)

BASE = "https://ref.supabase.co"


def _serve(requests_mock, bundle: bytes, bundle_sha: str):
    files = {
        "rf-v1/rf_severity.joblib": bundle,
        "rf-v1/evaluation_report.json": json.dumps({"bundle_sha256": bundle_sha}).encode(),
        "unet-ssl4eo-v1/evaluation_report.json": b'{"threshold": 0.35}',
    }
    for name, body in files.items():
        requests_mock.get(f"{BASE}/storage/v1/object/agrishield-private/models/{name}", content=body)


def test_fetch_downloads_and_verifies(requests_mock, tmp_path):
    bundle = b"model-bytes"
    _serve(requests_mock, bundle, hashlib.sha256(bundle).hexdigest())
    got = model_files.fetch(tmp_path, BASE, "service-key")
    assert (tmp_path / "rf-v1/rf_severity.joblib").read_bytes() == bundle
    assert len(got) == 3
    assert requests_mock.request_history[0].headers["Authorization"] == "Bearer service-key"


def test_fetch_refuses_a_bundle_that_does_not_match_its_report(requests_mock, tmp_path):
    _serve(requests_mock, b"tampered", "0" * 64)
    with pytest.raises(SystemExit, match="bundle_sha256"):
        model_files.fetch(tmp_path, BASE, "service-key")


def test_fetch_trims_pasted_key_and_never_echoes_it(requests_mock, tmp_path):
    bundle = b"model-bytes"
    _serve(requests_mock, bundle, hashlib.sha256(bundle).hexdigest())
    model_files.fetch(tmp_path, BASE + "/\n", "service-key\n")
    assert requests_mock.request_history[0].headers["apikey"] == "service-key"


def test_fetch_error_does_not_contain_the_key(requests_mock, tmp_path):
    requests_mock.get(re.compile(".*"), status_code=403)
    with pytest.raises(SystemExit) as exc:
        model_files.fetch(tmp_path, BASE, "secret-service-key")
    assert "secret-service-key" not in str(exc.value)
    assert "403" in str(exc.value)
