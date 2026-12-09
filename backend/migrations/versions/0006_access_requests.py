"""access requests: self sign-up asks for a role, an admin approves or rejects

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-08

A person who signs up has a pending profile and no roles. They file one access request for an organisation
(farmer, analyst or reviewer; never admin). An admin of that organisation approves it (grants the role and
activates the profile) or rejects it with a note.

Grants and RLS (doc 07):
* agrishield_api: SELECT, INSERT, and UPDATE of the decision columns only. No DELETE: requests are a record.
* authenticated: SELECT of the caller's own requests (profile_id = auth.uid()); no writes.
* anon, service_role, PUBLIC: nothing.
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "access_requests",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("profile_id", sa.UUID(), nullable=False),
        sa.Column("org_id", sa.UUID(), nullable=False),
        sa.Column("requested_role", sa.String(length=32), nullable=False),
        sa.Column("full_name", sa.String(length=120), nullable=True),
        sa.Column("contact_email", sa.String(length=320), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "requested_role IN ('farmer', 'analyst', 'reviewer')", name=op.f("ck_access_requests_requested_role_valid")
        ),
        sa.CheckConstraint("status IN ('pending', 'approved', 'rejected')", name=op.f("ck_access_requests_status_valid")),
        sa.CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)", name=op.f("ck_access_requests_decision_consistent")
        ),
        sa.CheckConstraint(
            "status <> 'rejected' OR decision_note IS NOT NULL", name=op.f("ck_access_requests_rejection_has_note")
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["profiles.id"], name=op.f("fk_access_requests_profile_id_profiles"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["org_id"], ["organizations.id"], name=op.f("fk_access_requests_org_id_organizations"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["profiles.id"], name=op.f("fk_access_requests_decided_by_profiles"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_access_requests")),
    )
    op.create_index(op.f("ix_access_requests_profile_id"), "access_requests", ["profile_id"], unique=False)
    op.create_index(op.f("ix_access_requests_org_id"), "access_requests", ["org_id"], unique=False)
    op.create_index(
        "ix_access_requests_org_status_created", "access_requests", ["org_id", "status", "created_at"], unique=False
    )
    op.create_index(
        "uq_access_requests_one_pending",
        "access_requests",
        ["profile_id", "org_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.execute("ALTER TABLE public.access_requests ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON public.access_requests FROM PUBLIC, anon, authenticated, service_role")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE (status, decision_note, decided_by, decided_at) "
        "ON public.access_requests TO agrishield_api"
    )
    op.execute(
        "CREATE POLICY server_api_all ON public.access_requests AS PERMISSIVE FOR ALL TO agrishield_api "
        "USING (true) WITH CHECK (true)"
    )
    op.execute("GRANT SELECT ON public.access_requests TO authenticated")
    op.execute(
        "CREATE POLICY authenticated_select ON public.access_requests AS PERMISSIVE FOR SELECT TO authenticated "
        "USING (profile_id = (SELECT auth.uid()))"
    )


def downgrade():
    op.drop_table("access_requests")
