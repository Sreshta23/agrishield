"""integrity triggers (claim state machine, append-only evidence) and reference data

Defense in depth: Flask enforces these rules first; the database rejects any path that bypasses Flask.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

ROLES = [
    ("farmer", "Owns farmer records; registers fields and submits own claims"),
    ("analyst", "Prepares evidence: events, processing jobs, discrepancies, reports"),
    ("reviewer", "Reviews evidence and makes the human claim decision"),
    ("admin", "Manages organization membership and reads audit logs"),
]

UPDATED_AT_TABLES = [
    "organizations",
    "profiles",
    "farmers",
    "agricultural_fields",
    "disaster_events",
    "processing_jobs",
]
APPEND_ONLY_TABLES = ["audit_logs", "claim_status_history", "assessment_reviews", "reports", "satellite_acquisitions"]

ALLOWED_TRANSITIONS = [
    ("draft", "submitted"),
    ("draft", "withdrawn"),
    ("submitted", "under_review"),
    ("submitted", "withdrawn"),
    ("under_review", "returned"),
    ("under_review", "approved"),
    ("under_review", "rejected"),
    ("returned", "submitted"),
    ("returned", "withdrawn"),
]


def upgrade():
    op.execute("CREATE SCHEMA IF NOT EXISTS agrishield_private")
    op.execute("REVOKE ALL ON SCHEMA agrishield_private FROM PUBLIC")

    for code, description in ROLES:
        op.execute(
            f"INSERT INTO roles (code, description) VALUES ('{code}', '{description}') ON CONFLICT (code) DO NOTHING"
        )

    op.execute(
        """
        CREATE FUNCTION agrishield_private.set_updated_at() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
          NEW.updated_at := now();
          RETURN NEW;
        END $$;
        """
    )
    for table in UPDATED_AT_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_updated_at BEFORE UPDATE ON public.{table} "
            "FOR EACH ROW EXECUTE FUNCTION agrishield_private.set_updated_at()"
        )

    pairs = ", ".join(f"('{a}','{b}')" for a, b in ALLOWED_TRANSITIONS)
    op.execute(
        f"""
        CREATE FUNCTION agrishield_private.enforce_claim_rules() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
          IF TG_OP = 'INSERT' THEN
            IF NEW.status <> 'draft' OR NEW.version <> 1 THEN
              RAISE EXCEPTION 'new claims must start as draft version 1' USING ERRCODE = 'P0001';
            END IF;
            RETURN NEW;
          END IF;
          IF OLD.status IN ('approved', 'rejected', 'withdrawn') THEN
            RAISE EXCEPTION 'claim is in a terminal state' USING ERRCODE = 'P0001';
          END IF;
          IF NEW.status IS DISTINCT FROM OLD.status
             AND (OLD.status, NEW.status) NOT IN ({pairs}) THEN
            RAISE EXCEPTION 'invalid claim status transition' USING ERRCODE = 'P0001';
          END IF;
          IF NEW.version <> OLD.version + 1 THEN
            RAISE EXCEPTION 'claim version must increase by exactly 1 per update' USING ERRCODE = 'P0001';
          END IF;
          IF NEW.org_id <> OLD.org_id OR NEW.farmer_id <> OLD.farmer_id OR NEW.claim_number <> OLD.claim_number THEN
            RAISE EXCEPTION 'claim ownership fields are immutable' USING ERRCODE = 'P0001';
          END IF;
          NEW.updated_at := now();
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_insurance_claims_rules BEFORE INSERT OR UPDATE ON public.insurance_claims "
        "FOR EACH ROW EXECUTE FUNCTION agrishield_private.enforce_claim_rules()"
    )

    op.execute(
        """
        CREATE FUNCTION agrishield_private.reject_mutation() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
          RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'P0001';
        END $$;
        """
    )
    for table in APPEND_ONLY_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON public.{table} "
            "FOR EACH ROW EXECUTE FUNCTION agrishield_private.reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER trg_{table}_no_truncate BEFORE TRUNCATE ON public.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION agrishield_private.reject_mutation()"
        )

    # Model output is immutable; only the denormalized review_status may change.
    op.execute(
        """
        CREATE FUNCTION agrishield_private.restrict_assessment_update() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'damage assessments cannot be deleted' USING ERRCODE = 'P0001';
          END IF;
          IF (to_jsonb(NEW) - 'review_status') <> (to_jsonb(OLD) - 'review_status') THEN
            RAISE EXCEPTION 'damage assessment model output is immutable' USING ERRCODE = 'P0001';
          END IF;
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_damage_assessments_immutable BEFORE UPDATE OR DELETE ON public.damage_assessments "
        "FOR EACH ROW EXECUTE FUNCTION agrishield_private.restrict_assessment_update()"
    )

    # Artifact rows: only retention fields may change; bytes are referenced by immutable key+checksum.
    op.execute(
        """
        CREATE FUNCTION agrishield_private.restrict_artifact_update() RETURNS trigger
        LANGUAGE plpgsql SET search_path = '' AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'artifact rows are retained; set retention_state instead' USING ERRCODE = 'P0001';
          END IF;
          IF (to_jsonb(NEW) - ARRAY['retention_state','retain_until','deleted_at'])
             <> (to_jsonb(OLD) - ARRAY['retention_state','retain_until','deleted_at']) THEN
            RAISE EXCEPTION 'artifact identity and checksum are immutable' USING ERRCODE = 'P0001';
          END IF;
          IF OLD.retention_state = 'deleted' THEN
            RAISE EXCEPTION 'deleted artifacts cannot be restored' USING ERRCODE = 'P0001';
          END IF;
          RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_artifacts_restrict BEFORE UPDATE OR DELETE ON public.artifacts "
        "FOR EACH ROW EXECUTE FUNCTION agrishield_private.restrict_artifact_update()"
    )


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS trg_artifacts_restrict ON public.artifacts")
    op.execute("DROP TRIGGER IF EXISTS trg_damage_assessments_immutable ON public.damage_assessments")
    for table in APPEND_ONLY_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_no_truncate ON public.{table}")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_append_only ON public.{table}")
    op.execute("DROP TRIGGER IF EXISTS trg_insurance_claims_rules ON public.insurance_claims")
    for table in UPDATED_AT_TABLES:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_updated_at ON public.{table}")
    for fn in (
        "restrict_artifact_update",
        "restrict_assessment_update",
        "reject_mutation",
        "enforce_claim_rules",
        "set_updated_at",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS agrishield_private.{fn}()")
    # Reference rows are left in place only if referenced; otherwise removed.
    op.execute(
        "DELETE FROM roles r WHERE NOT EXISTS (SELECT 1 FROM profile_roles pr WHERE pr.role_code = r.code)"
    )
    op.execute("DROP SCHEMA IF EXISTS agrishield_private")
