"""Serve the built React website (``frontend/dist``) from the same Flask app as the API.

Same origin as ``/api``, so the browser needs no CORS and the website keeps calling relative ``/api/...`` paths,
exactly as behind the Vite dev proxy or the Render rewrite. Any path that is not a file in the web folder gets
``index.html`` (client-side routes such as ``/claims/<id>`` survive a browser refresh). API paths never fall
through to the website: they keep the API's JSON 404.
"""

from __future__ import annotations

from pathlib import Path

from flask import Blueprint, Flask, abort, send_from_directory
from werkzeug.exceptions import NotFound

# The API answers with "default-src 'none'" (set with setdefault in agrishield/observability.py). The website needs
# its own scripts, styles (Leaflet sets inline styles), images (map tiles, signed evidence PNGs from Supabase
# Storage, data:/blob: previews), fonts, and fetches to /api and Supabase Auth.
WEB_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; font-src 'self' data:; "
    "connect-src 'self' https://*.supabase.co; worker-src 'self' blob:; object-src 'none'; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
ASSET_CACHE = "public, max-age=31536000, immutable"  # Vite file names carry a content hash


def _is_api_path(path: str) -> bool:
    return path in {"api", "healthz"} or path.startswith("api/")


def register_web(app: Flask, dist_dir: Path) -> None:
    dist_dir = Path(dist_dir).resolve()
    if not (dist_dir / "index.html").is_file():
        raise ValueError(f"web folder must contain index.html: {dist_dir}")

    bp = Blueprint("web", __name__)

    def index():
        response = send_from_directory(dist_dir, "index.html")
        response.headers["Cache-Control"] = "no-cache"
        return response

    @bp.get("/", defaults={"path": ""})
    @bp.get("/<path:path>")
    def serve(path: str):
        if _is_api_path(path):
            abort(404)
        if path:
            try:
                # send_from_directory uses werkzeug.security.safe_join: "..", absolute paths and backslashes
                # never leave the web folder (the config folder with the secrets is a sibling of it).
                response = send_from_directory(dist_dir, path)
            except NotFound:
                return index()
            response.headers["Cache-Control"] = ASSET_CACHE if path.startswith("assets/") else "no-cache"
            return response
        return index()

    @bp.after_request
    def _web_headers(response):
        # Website files only; an API-style JSON error raised here keeps the API's strict policy.
        if response.mimetype != "application/json":
            response.headers["Content-Security-Policy"] = WEB_CSP
        return response

    app.register_blueprint(bp)
