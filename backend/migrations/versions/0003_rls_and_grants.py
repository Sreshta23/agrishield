"""least-privilege grants, server role, and deny-by-default row level security

See docs/07_rls_and_db_access.md for the reason behind every grant and policy.

* All app tables: RLS enabled; privileges revoked from PUBLIC, anon, authenticated, service_role
  (Supabase grants these by default on the public schema).
* `authenticated`: SELECT-only on selected tables, filtered by policies scoped to auth.uid(), active
  profile, organization membership, role and ownership. No direct writes (writes go through Flask).
* `anon`: nothing.
* `service_role`: nothing on app tables (its key is used server-side for Storage only); a leaked key
  therefore cannot read app tables through the Data API.
* `agrishield_api`: Flask's runtime role. RLS policy allows it all rows because Flask performs
  authorization; privileges are limited (no DELETE/TRUNCATE/DDL, append-only tables insert-only,
  column-level UPDATE on evidence tables).

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

ALL_TABLES = [
    "organizations",
    "profiles",
    "roles",
    "profile_roles",
    "farmers",
    "agricultural_fields",
    "disaster_events",
    "insurance_claims",
    "claim_status_history",
    "processing_jobs",
    "satellite_acquisitions",
    "artifacts",
    "damage_assessments",
    "assessment_reviews",
    "claim_discrepancies",
    "reports",
    "audit_logs",
]

API_GRANTS = {
    "organizations": "SELECT, INSERT, UPDATE",
    "profiles": "SELECT, INSERT, UPDATE",
    "roles": "SELECT",
    "profile_roles": "SELECT, INSERT, UPDATE (revoked_at, revoked_by)",
    "farmers": "SELECT, INSERT, UPDATE",
    "agricultural_fields": "SELECT, INSERT, UPDATE",
    "disaster_events": "SELECT, INSERT, UPDATE",
    "insurance_claims": "SELECT, INSERT, UPDATE",
    "claim_status_history": "SELECT, INSERT",
    "processing_jobs": "SELECT, INSERT, UPDATE",
    "satellite_acquisitions": "SELECT, INSERT",
    "artifacts": "SELECT, INSERT, UPDATE (retention_state, retain_until, deleted_at)",
    "damage_assessments": "SELECT, INSERT, UPDATE (review_status)",
    "assessment_reviews": "SELECT, INSERT",
    "claim_discrepancies": "SELECT, INSERT, UPDATE",
    "reports": "SELECT, INSERT",
    "audit_logs": "SELECT, INSERT",
}

P = "agrishield_private"
UID = "(SELECT auth.uid())"

# Policies for the `authenticated` role (Supabase Data API). SELECT only.
AUTHENTICATED_SELECT_POLICIES = {
    "organizations": f"{P}.is_active_member(id)",
    "profiles": f"id = {UID} OR {P}.is_admin_of_profile(id)",
    "roles": "true",
    "profile_roles": f"profile_id = {UID} OR {P}.has_org_role(org_id, ARRAY['admin'])",
    "farmers": f"deleted_at IS NULL AND ({P}.is_staff(org_id) OR "
    f"(profile_id = {UID} AND {P}.has_org_role(org_id, ARRAY['farmer'])))",
    "agricultural_fields": f"deleted_at IS NULL AND ({P}.is_staff(org_id) OR {P}.owns_farmer(farmer_id))",
    "disaster_events": f"{P}.is_active_member(org_id)",
    "insurance_claims": f"{P}.is_staff(org_id) OR {P}.owns_farmer(farmer_id)",
    "claim_status_history": f"{P}.can_read_claim(claim_id)",
    "processing_jobs": f"{P}.is_staff(org_id)",
    "satellite_acquisitions": f"{P}.is_staff(org_id)",
    "artifacts": f"retention_state <> 'deleted' AND {P}.is_staff(org_id)",
    "damage_assessments": f"{P}.is_staff(org_id)",
    "assessment_reviews": f"{P}.is_staff_for_assessment(assessment_id)",
    "claim_discrepancies": f"{P}.is_staff(org_id)",
    "reports": f"{P}.is_staff(org_id)",
    # audit_logs: intentionally no authenticated policy or grant (admins read via Flask, audited).
}

HELPERS = f"""
CREATE FUNCTION {P}.is_active_profile() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT EXISTS (SELECT 1 FROM public.profiles p WHERE p.id = auth.uid() AND p.status = 'active')
$$;

CREATE FUNCTION {P}.has_org_role(target_org uuid, wanted text[]) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT {P}.is_active_profile() AND EXISTS (
    SELECT 1 FROM public.profile_roles pr
    WHERE pr.profile_id = auth.uid() AND pr.org_id = target_org
      AND pr.revoked_at IS NULL AND pr.role_code = ANY (wanted))
$$;

CREATE FUNCTION {P}.is_active_member(target_org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT {P}.has_org_role(target_org, ARRAY['farmer','analyst','reviewer','admin'])
$$;

CREATE FUNCTION {P}.is_staff(target_org uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT {P}.has_org_role(target_org, ARRAY['analyst','reviewer','admin'])
$$;

CREATE FUNCTION {P}.owns_farmer(target_farmer uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.farmers f
    WHERE f.id = target_farmer AND f.deleted_at IS NULL AND f.profile_id = auth.uid()
      AND {P}.has_org_role(f.org_id, ARRAY['farmer']))
$$;

CREATE FUNCTION {P}.can_read_claim(target_claim uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.insurance_claims c
    WHERE c.id = target_claim AND ({P}.is_staff(c.org_id) OR {P}.owns_farmer(c.farmer_id)))
$$;

CREATE FUNCTION {P}.is_staff_for_assessment(target_assessment uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.damage_assessments a
    WHERE a.id = target_assessment AND {P}.is_staff(a.org_id))
$$;

CREATE FUNCTION {P}.is_admin_of_profile(target_profile uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = '' AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.profile_roles pr
    WHERE pr.profile_id = target_profile AND pr.revoked_at IS NULL
      AND {P}.has_org_role(pr.org_id, ARRAY['admin']))
$$;
"""
HELPER_SIGNATURES = [
    "is_active_profile()",
    "has_org_role(uuid, text[])",
    "is_active_member(uuid)",
    "is_staff(uuid)",
    "owns_farmer(uuid)",
    "can_read_claim(uuid)",
    "is_staff_for_assessment(uuid)",
    "is_admin_of_profile(uuid)",
]


def upgrade():
    op.execute(
        """
        DO $$
        BEGIN
          IF to_regprocedure('auth.uid()') IS NULL
             OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated')
             OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
             OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
            RAISE EXCEPTION 'Supabase auth.uid() and roles not found. On local PostgreSQL apply '
                            'backend/db/supabase_local_shim.sql first (never on Supabase).';
          END IF;
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agrishield_api') THEN
            -- NOLOGIN: the client DBA enables login with a secret-manager password (docs/11).
            CREATE ROLE agrishield_api NOLOGIN NOINHERIT NOCREATEDB NOCREATEROLE NOREPLICATION;
          END IF;
        END $$;
        """
    )
    op.execute("ALTER ROLE agrishield_api SET statement_timeout = '15s'")
    op.execute("ALTER ROLE agrishield_api SET idle_in_transaction_session_timeout = '60s'")
    op.execute("ALTER ROLE agrishield_api SET search_path = public")
    op.execute("GRANT USAGE ON SCHEMA public TO agrishield_api")

    op.execute(HELPERS)
    for sig in HELPER_SIGNATURES:
        op.execute(f"REVOKE ALL ON FUNCTION {P}.{sig} FROM PUBLIC, anon")
        op.execute(f"GRANT EXECUTE ON FUNCTION {P}.{sig} TO authenticated")
    op.execute(f"GRANT USAGE ON SCHEMA {P} TO authenticated")

    for table in ALL_TABLES:
        op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, anon, authenticated, service_role")
        op.execute(f"GRANT {API_GRANTS[table]} ON public.{table} TO agrishield_api")
        op.execute(
            f"CREATE POLICY server_api_all ON public.{table} AS PERMISSIVE FOR ALL TO agrishield_api "
            "USING (true) WITH CHECK (true)"
        )
    op.execute("REVOKE ALL ON SEQUENCE public.audit_logs_id_seq FROM PUBLIC, anon, authenticated, service_role")
    op.execute("GRANT USAGE ON SEQUENCE public.audit_logs_id_seq TO agrishield_api")
    # Readiness check compares the applied revision with the code's head; nobody else needs it.
    op.execute("ALTER TABLE public.alembic_version ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON public.alembic_version FROM PUBLIC, anon, authenticated, service_role")
    op.execute("GRANT SELECT ON public.alembic_version TO agrishield_api")
    op.execute("CREATE POLICY server_api_read ON public.alembic_version FOR SELECT TO agrishield_api USING (true)")

    for table, using in AUTHENTICATED_SELECT_POLICIES.items():
        op.execute(f"GRANT SELECT ON public.{table} TO authenticated")
        op.execute(
            f"CREATE POLICY authenticated_select ON public.{table} AS PERMISSIVE FOR SELECT TO authenticated "
            f"USING ({using})"
        )


def downgrade():
    for table in AUTHENTICATED_SELECT_POLICIES:
        op.execute(f"DROP POLICY IF EXISTS authenticated_select ON public.{table}")
        op.execute(f"REVOKE SELECT ON public.{table} FROM authenticated")
    op.execute("REVOKE ALL ON SEQUENCE public.audit_logs_id_seq FROM agrishield_api")
    op.execute("DROP POLICY IF EXISTS server_api_read ON public.alembic_version")
    op.execute("REVOKE SELECT ON public.alembic_version FROM agrishield_api")
    op.execute("ALTER TABLE public.alembic_version DISABLE ROW LEVEL SECURITY")
    for table in ALL_TABLES:
        op.execute(f"DROP POLICY IF EXISTS server_api_all ON public.{table}")
        op.execute(f"REVOKE ALL ON public.{table} FROM agrishield_api")
        # RLS stays enabled with no policies => deny-by-default for non-owner roles after downgrade.
    op.execute(f"REVOKE USAGE ON SCHEMA {P} FROM authenticated")
    for sig in HELPER_SIGNATURES:
        op.execute(f"DROP FUNCTION IF EXISTS {P}.{sig}")
    op.execute("REVOKE USAGE ON SCHEMA public FROM agrishield_api")
    # The cluster-level role agrishield_api is intentionally not dropped (it may hold sessions or be
    # referenced by other databases). Drop it manually after review if needed.
