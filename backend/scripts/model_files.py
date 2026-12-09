"""Model files live in the private Supabase bucket (never in Git). Never prints secrets.

python scripts/model_files.py upload <local-runs-dir>   # laptop: copy RF bundle + reports to the bucket
python scripts/model_files.py fetch  <dest-dir>         # host build step: download them and verify checksums

Uses SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment (or backend/.env.supabase for upload).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import requests

BUCKET = os.environ.get("STORAGE_BUCKET", "agrishield-private")
PREFIX = "models"
FILES = (
    "rf-v1/rf_severity.joblib",
    "rf-v1/evaluation_report.json",
    "unet-ssl4eo-v1/evaluation_report.json",
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _headers(key: str) -> dict[str, str]:
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def fetch(dest: Path, base_url: str, key: str) -> list[Path]:
    """Download every model file and check the RF bundle against its report's bundle_sha256."""
    base_url, key = base_url.strip().rstrip("/"), key.strip()  # dashboard pastes can end in a newline
    out = []
    for name in FILES:
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        url = f"{base_url}/storage/v1/object/{BUCKET}/{PREFIX}/{name}"
        try:
            with requests.get(url, headers=_headers(key), stream=True, timeout=120) as r:
                if r.status_code != 200:
                    raise SystemExit(f"could not fetch {name}: HTTP {r.status_code}")
                with target.open("wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
        except requests.RequestException as exc:  # never let requests echo the key in a build log
            raise SystemExit(f"could not fetch {name}: {type(exc).__name__}") from None
        out.append(target)
    report = json.loads((dest / "rf-v1/evaluation_report.json").read_text(encoding="utf-8"))
    if _sha256(dest / "rf-v1/rf_severity.joblib") != report.get("bundle_sha256"):
        raise SystemExit("rf_severity.joblib does not match bundle_sha256 in its evaluation report")
    return out


def upload(src: Path, base_url: str, key: str) -> None:
    for name in FILES:
        path = src / name
        url = f"{base_url.rstrip('/')}/storage/v1/object/{BUCKET}/{PREFIX}/{name}"
        ctype = "application/json" if name.endswith(".json") else "application/octet-stream"
        with path.open("rb") as f:
            r = requests.post(
                url, data=f, headers={**_headers(key), "Content-Type": ctype, "x-upsert": "true"}, timeout=300
            )
        r.raise_for_status()
        print(f"uploaded {name} ({path.stat().st_size / 1048576:.1f} MB, sha256 {_sha256(path)[:12]}...)")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in {"upload", "fetch"}:
        raise SystemExit(__doc__)
    cmd, folder = sys.argv[1], Path(sys.argv[2])
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if cmd == "upload" and not (url and key):
        sys.path.insert(0, str(Path(__file__).parent))
        from supabase_env import load

        env = load()
        url, key = env["SUPABASE_URL"], env["SUPABASE_SERVICE_ROLE_KEY"]
    if not (url and key):
        raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required")
    if cmd == "upload":
        upload(folder, url, key)
    else:
        for p in fetch(folder, url, key):
            print(f"fetched {p.relative_to(folder)} ({p.stat().st_size / 1048576:.1f} MB)")
