"""Unit tests: configuration guards (no MySQL/SQLite, production safety) and geometry (REQ-F1, REQ-F2)."""

import pytest

from agrishield.config import ConfigError, load_settings
from agrishield.services.geometry import GeometryError, geodesic_area_m2, validate_boundary

BASE = {
    "APP_ENV": "development",
    "DATABASE_URL": "postgresql://u:p@localhost:5432/db?sslmode=disable",
    "AUTH_DEV_LOGIN_ENABLED": "true",
    "AUTH_DEV_SIGNING_SECRET": "s" * 40,
    "STORAGE_SIGNING_SECRET": "k",
}


def settings(**kw):
    return load_settings({**BASE, **kw})


@pytest.mark.parametrize(
    "url",
    [
        "mysql://u:p@h/db",
        "mysql+pymysql://u:p@h/db",
        "mariadb://u:p@h/db",
        "sqlite:///app.db",
        "",
        "http://x",
    ],
)
def test_only_postgresql_urls_accepted(url):
    with pytest.raises(ConfigError) as exc:
        settings(DATABASE_URL=url)
    assert "p@" not in str(exc.value)  # never echo credentials


def test_postgres_url_normalized_to_psycopg3():
    assert settings().database_url.startswith("postgresql+psycopg://")


PROD = {
    "APP_ENV": "production",
    "DATABASE_URL": "postgresql://u:p@db.example:6543/postgres?sslmode=require",
    "AUTH_JWT_ISSUER": "https://ref.supabase.co/auth/v1",
    "AUTH_JWKS_URL": "https://ref.supabase.co/auth/v1/.well-known/jwks.json",
    "STORAGE_BACKEND": "supabase",
    "SUPABASE_URL": "https://ref.supabase.co",
    "SUPABASE_SERVICE_ROLE_KEY": "server-side-only",
    "CORS_ALLOWED_ORIGINS": "https://app.example",
    "IMAGERY_PROVIDER": "earthengine",
    "GEE_PROJECT": "agrishield-prod",
}


def test_production_config_valid():
    s = load_settings(PROD)
    assert s.is_production_like and "server-side-only" not in repr(s)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"AUTH_DEV_LOGIN_ENABLED": "true", "AUTH_DEV_SIGNING_SECRET": "s" * 40}, "AUTH_DEV_LOGIN_ENABLED"),
        ({"STORAGE_BACKEND": "local", "STORAGE_SIGNING_SECRET": "k"}, "Local object storage"),
        ({"DATABASE_URL": "postgresql://u:p@db.example/postgres?sslmode=disable"}, "sslmode"),
        ({"DATABASE_URL": "postgresql://u:p@db.example/postgres"}, "sslmode"),
        ({"CORS_ALLOWED_ORIGINS": "*"}, "CORS"),
        ({"IMAGERY_PROVIDER": "fixture"}, "fixture"),
    ],
)
def test_production_guards(override, message):
    with pytest.raises(ConfigError, match=message):
        load_settings({**PROD, **override})


def test_dev_secret_minimum_length():
    with pytest.raises(ConfigError):
        settings(AUTH_DEV_SIGNING_SECRET="short")


# ---- geometry ------------------------------------------------------------------------------------
def square(lon0, lat0, d):
    return {
        "type": "Polygon",
        "coordinates": [
            [[lon0, lat0], [lon0 + d, lat0], [lon0 + d, lat0 + d], [lon0, lat0 + d], [lon0, lat0]]
        ],
    }


def test_geodesic_area_equator_square():
    # 0.009 degrees ≈ 1 km at the equator: ~1.0e6 m² (REQ-F2), not degree-based.
    g = validate_boundary(square(0.0, 0.0, 0.009))
    assert g.area_m2 == pytest.approx(1_000_000, rel=0.005)
    assert g.area_method == "geodesic-wgs84-pyproj"


def test_area_shrinks_with_latitude():
    eq = validate_boundary(square(0.0, 0.0, 0.009)).area_m2
    north = validate_boundary(square(0.0, 60.0, 0.009)).area_m2
    assert north == pytest.approx(eq * 0.5, rel=0.02)


def test_feature_wrapper_and_orientation_normalized():
    cw = {
        "type": "Feature",
        "properties": {},
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[10, 10], [10, 10.01], [10.01, 10.01], [10.01, 10], [10, 10]]],
        },
    }
    g = validate_boundary(cw)
    from shapely.geometry import shape

    assert shape(g.geojson).exterior.is_ccw


@pytest.mark.parametrize(
    ("boundary", "fragment"),
    [
        ({"type": "Point", "coordinates": [0, 0]}, "Polygon or MultiPolygon"),
        ({"type": "FeatureCollection", "features": []}, "FeatureCollection"),
        (
            {"type": "Polygon", "coordinates": [[[17.4, 78.4], [17.4, 95.0], [17.5, 95.0], [17.4, 78.4]]]},
            "[latitude, longitude]",
        ),
        ({"type": "Polygon", "coordinates": [[[200, 0], [201, 0], [201, 1], [200, 0]]]}, "out of range"),
        ({"type": "Polygon", "coordinates": [[[0, 0], [0.01, 0], [0.01, 0.01]]]}, "at least 4"),
        ({"type": "Polygon", "coordinates": [[[0, 0], [0.01, 0], [0.01, 0.01], [0, 0.011]]]}, "closed"),
        # bow-tie (self-intersection)
        (
            {"type": "Polygon", "coordinates": [[[0, 0], [0.01, 0.01], [0.01, 0], [0, 0.01], [0, 0]]]},
            "invalid",
        ),
        (square(0, 0, 0.00005), "below"),
        (square(0, 0, 1.0), "exceeds 10 000 ha"),
        ({"type": "Polygon", "coordinates": [[[0, 0], ["a", 0], [1, 1], [0, 0]]]}, "finite numbers"),
        (
            {**square(0, 0, 0.009), "crs": {"type": "name", "properties": {"name": "EPSG:32644"}}},
            "CRS mismatch",
        ),
    ],
)
def test_invalid_boundaries_rejected(boundary, fragment):
    with pytest.raises(GeometryError, match=None) as exc:
        validate_boundary(boundary)
    assert fragment.lower() in str(exc.value).lower()


def test_crs84_name_accepted():
    b = {
        **square(0, 0, 0.009),
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
    }
    assert validate_boundary(b).status == "valid"


def test_large_field_flagged_for_review():
    assert validate_boundary(square(0, 0, 0.03)).status == "needs_review"


def test_geodesic_area_helper():
    from shapely.geometry import shape

    assert geodesic_area_m2(shape(square(0, 0, 0.009))) > 0
