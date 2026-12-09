"""Flask CLI: worker, local development helpers, admin bootstrap, retention, OpenAPI export."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import click
from flask import Flask, current_app
from flask.cli import AppGroup
from sqlalchemy import create_engine, select, text

from .extensions import db

DEMO_ORG_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
DEMO_USERS = {
    "admin": (uuid.UUID("00000000-0000-4000-8000-0000000000a1"), "Ada Admin"),
    "analyst": (uuid.UUID("00000000-0000-4000-8000-0000000000a2"), "Ana Analyst"),
    "reviewer": (uuid.UUID("00000000-0000-4000-8000-0000000000a3"), "Rui Reviewer"),
    "farmer": (uuid.UUID("00000000-0000-4000-8000-0000000000a4"), "Fen Farmer"),
}
DEMO_BOUNDARY = {
    "type": "Polygon",
    "coordinates": [
        [[78.4000, 17.4000], [78.4060, 17.4000], [78.4060, 17.4045], [78.4000, 17.4045], [78.4000, 17.4000]]
    ],
}


def _require_local() -> None:
    settings = current_app.config["SETTINGS"]
    if settings.app_env not in {"development", "test"}:
        raise click.ClickException("This command is only available in development/test environments.")


def register_cli(app: Flask) -> None:
    worker = AppGroup("worker", help="Background processing worker.")
    dev = AppGroup("dev", help="Local development helpers (refused outside development/test).")
    retention = AppGroup("retention", help="Artifact retention operations.")
    openapi = AppGroup("openapi", help="API contract.")
    gee = AppGroup("gee", help="Google Earth Engine imagery provider.")
    admin = AppGroup("admin", help="One-time administration bootstrap.")

    @gee.command("check")
    @click.option("--project", default=None, help="Cloud project id (defaults to GEE_PROJECT).")
    @click.option("--lon", type=float, default=78.405, show_default=True)
    @click.option("--lat", type=float, default=17.404, show_default=True)
    @click.option("--start", default="2025-06-01", show_default=True)
    @click.option("--end", default="2025-07-31", show_default=True)
    def gee_check(project, lon, lat, start, end) -> None:
        """Authenticate, list Sentinel-2 scenes and the nearest Sentinel-1 pass over a small test area."""
        from datetime import date

        from .pipeline.providers.earthengine import EarthEngineImageryProvider, LiveEarthEngineClient

        settings = app.config["SETTINGS"]
        project = project or settings.gee_project
        if not project:
            raise click.ClickException("Pass --project or set GEE_PROJECT.")
        d = 0.003
        aoi = {
            "type": "Polygon",
            "coordinates": [
                [
                    [lon - d, lat - d],
                    [lon + d, lat - d],
                    [lon + d, lat + d],
                    [lon - d, lat + d],
                    [lon - d, lat - d],
                ]
            ],
        }
        provider = EarthEngineImageryProvider(
            LiveEarthEngineClient(project, settings.gee_service_account_key)
        )
        refs = provider.search(aoi, date.fromisoformat(start), date.fromisoformat(end), 40)
        click.echo(f"Sentinel-2 scenes (<=40% cloud): {len(refs)}")
        for r in refs[:5]:
            click.echo(f"  {r.acquired_at:%Y-%m-%d} cloud {r.cloud_cover_pct}%  {r.source_id}")
        if refs:
            scene = provider.fetch(refs[0], aoi)
            b8 = scene.bands["B08"]
            click.echo(
                f"Fetched {b8.shape[1]}x{b8.shape[0]} px in {scene.crs}; mean NIR reflectance {float(b8[b8 == b8].mean()):.3f}"
            )
            click.echo("SAR: " + (f"{scene.sar_ref.source_id}" if scene.sar_ref else "none within 12 days"))
        click.echo("Earth Engine OK")

    @worker.command("run")
    @click.option("--max-jobs", type=int, default=None, help="Exit after processing N jobs.")
    def worker_run(max_jobs: int | None) -> None:
        from .worker import run_forever

        run_forever(stop_after=max_jobs)

    @worker.command("drain")
    def worker_drain() -> None:
        """Process runnable jobs until the queue is empty (useful locally and in tests)."""
        from .worker import run_once, worker_id

        wid, n = worker_id(), 0
        while run_once(wid) is not None:
            n += 1
        click.echo(f"processed {n} job(s)")

    @dev.command("enable-api-login")
    def enable_api_login() -> None:
        """Allow the local `agrishield_api` role to log in (local trust-auth cluster only)."""
        _require_local()
        settings = current_app.config["SETTINGS"]
        url = settings.migration_database_url
        if not url:
            raise click.ClickException("MIGRATION_DATABASE_URL is required")
        engine = create_engine(url)
        with engine.begin() as conn:
            conn.execute(text("ALTER ROLE agrishield_api WITH LOGIN"))
        engine.dispose()
        click.echo("agrishield_api can now log in to the local cluster.")

    @dev.command("seed")
    def seed() -> None:
        """Create a demo organization, four role-specific users, a farmer, field, event and draft claim."""
        _require_local()
        from .models import (
            AgriculturalField,
            ClaimStatusHistory,
            DisasterEvent,
            Farmer,
            InsuranceClaim,
            Organization,
            Profile,
            ProfileRole,
        )
        from .services.geometry import validate_boundary

        if db.session.get(Organization, DEMO_ORG_ID) is None:
            db.session.add(Organization(id=DEMO_ORG_ID, name="Demo Cooperative Insurer", slug="demo-coop"))
        for role, (pid, name) in DEMO_USERS.items():
            if db.session.get(Profile, pid) is None:
                db.session.add(Profile(id=pid, display_name=name, status="active"))
                db.session.flush()
                db.session.add(ProfileRole(profile_id=pid, org_id=DEMO_ORG_ID, role_code=role))
        db.session.flush()
        farmer_pid = DEMO_USERS["farmer"][0]
        farmer = db.session.execute(
            select(Farmer).where(Farmer.org_id == DEMO_ORG_ID, Farmer.external_ref == "FARM-0001")
        ).scalar_one_or_none()
        if farmer is None:
            farmer = Farmer(
                org_id=DEMO_ORG_ID,
                external_ref="FARM-0001",
                display_name="Demo farmer",
                profile_id=farmer_pid,
                consent_reference="DEMO-CONSENT-1",
                consent_recorded_at=datetime.now(UTC),
            )
            db.session.add(farmer)
            db.session.flush()
        field = (
            db.session.execute(select(AgriculturalField).where(AgriculturalField.farmer_id == farmer.id))
            .scalars()
            .first()
        )
        if field is None:
            g = validate_boundary(DEMO_BOUNDARY)
            field = AgriculturalField(
                org_id=DEMO_ORG_ID,
                farmer_id=farmer.id,
                name="North paddy (demo)",
                boundary_geojson=g.geojson,
                area_m2=g.area_m2,
                area_method=g.area_method,
                bbox=g.bbox,
                centroid_lon=g.centroid[0],
                centroid_lat=g.centroid[1],
                validation_status=g.status,
                validation_notes=g.notes,
            )
            db.session.add(field)
        event = (
            db.session.execute(select(DisasterEvent).where(DisasterEvent.org_id == DEMO_ORG_ID))
            .scalars()
            .first()
        )
        if event is None:
            event = DisasterEvent(
                org_id=DEMO_ORG_ID,
                event_type="flood",
                name="Demo monsoon flood",
                started_on=date(2026, 7, 2),
                ended_on=date(2026, 7, 6),
                source="demo seed",
                status="verified",
            )
            db.session.add(event)
        db.session.flush()
        if (
            db.session.execute(select(InsuranceClaim.id).where(InsuranceClaim.org_id == DEMO_ORG_ID)).first()
            is None
        ):
            claim = InsuranceClaim(
                org_id=DEMO_ORG_ID,
                claim_number="CLM-DEMO-000001",
                farmer_id=farmer.id,
                field_id=field.id,
                event_id=event.id,
                loss_date=date(2026, 7, 4),
                description="Standing crop submerged for several days (demo).",
                created_by=farmer_pid,
            )
            db.session.add(claim)
            db.session.flush()
            db.session.add(
                ClaimStatusHistory(
                    claim_id=claim.id,
                    from_status=None,
                    to_status="draft",
                    action="create",
                    actor_id=farmer_pid,
                )
            )
        db.session.commit()
        click.echo("Seeded demo organization 'demo-coop' with users: " + ", ".join(DEMO_USERS))

    @retention.command("sweep")
    @click.option("--dry-run", is_flag=True)
    def retention_sweep(dry_run: bool) -> None:
        from .services.retention import sweep

        click.echo(json.dumps(sweep(dry_run=dry_run)))

    @retention.command("reconcile")
    def retention_reconcile() -> None:
        from .services.retention import reconcile

        click.echo(json.dumps(reconcile()))

    @admin.command("bootstrap")
    @click.option(
        "--profile-id", required=True, type=click.UUID, help="The person's Supabase user id (auth.uid())."
    )
    @click.option("--org-name", required=True, help="Organisation name, e.g. 'AgriShield Pilot Insurer'.")
    @click.option("--org-slug", required=True, help="Lowercase slug, e.g. 'agrishield-pilot'.")
    def admin_bootstrap(profile_id: uuid.UUID, org_name: str, org_slug: str) -> None:
        """Make the FIRST administrator. Refused once any active admin role exists.

        The person signs in once first (that provisions a pending profile); then run this with their user id.
        Every later grant goes through the Administration page by an existing admin.
        """
        from .models import Organization, Profile, ProfileRole
        from .services.audit import record_audit

        existing = db.session.execute(
            select(ProfileRole.id)
            .where(ProfileRole.role_code == "admin", ProfileRole.revoked_at.is_(None))
            .limit(1)
        ).first()
        if existing is not None:
            raise click.ClickException(
                "An administrator already exists; grant roles from the Administration page."
            )
        profile = db.session.get(Profile, profile_id)
        if profile is None:
            raise click.ClickException(
                "No profile with that id. Ask the person to sign in to the app once first."
            )
        org = db.session.execute(
            select(Organization).where(Organization.slug == org_slug)
        ).scalar_one_or_none()
        if org is None:
            org = Organization(name=org_name, slug=org_slug)
            db.session.add(org)
            db.session.flush()
        db.session.add(ProfileRole(profile_id=profile_id, org_id=org.id, role_code="admin"))
        profile.status = "active"
        record_audit(
            "admin.bootstrap",
            "profile",
            profile_id,
            org_id=org.id,
            actor_type="system",
            metadata={"role": "admin"},
        )
        db.session.commit()
        click.echo(f"{profile_id} is now the administrator of '{org.slug}'.")

    @openapi.command("export")
    @click.argument("path", type=click.Path(dir_okay=False))
    def openapi_export(path: str) -> None:
        from .api.openapi import build_openapi

        Path(path).write_text(json.dumps(build_openapi(), indent=2, sort_keys=False) + "\n", encoding="utf-8")
        click.echo(f"wrote {path}")

    for group in (worker, dev, retention, openapi, gee, admin):
        app.cli.add_command(group)
