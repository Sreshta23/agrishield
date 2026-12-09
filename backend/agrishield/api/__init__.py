from __future__ import annotations

from flask import Flask


def register_api(app: Flask) -> None:
    from .routes import claims, core, evidence

    app.register_blueprint(core.health)
    app.register_blueprint(core.bp)
    app.register_blueprint(claims.bp)
    app.register_blueprint(evidence.bp)
