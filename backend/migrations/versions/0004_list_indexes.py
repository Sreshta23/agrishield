"""indexes for org-scoped list endpoints, added after measuring plans with 20k claims

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-06

Measured locally (PostgreSQL 16, 20k claims in one org): GET /claims without a status filter used a
sequential scan + top-N sort (~16 ms). These indexes serve the default newest-first lists.
On a large production table, create them CONCURRENTLY in a maintenance window instead (see docs/11).
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_insurance_claims_org_created", "insurance_claims", ["org_id", "created_at"])
    op.create_index("ix_processing_jobs_org_created", "processing_jobs", ["org_id", "created_at"])


def downgrade():
    op.drop_index("ix_processing_jobs_org_created", table_name="processing_jobs")
    op.drop_index("ix_insurance_claims_org_created", table_name="insurance_claims")
