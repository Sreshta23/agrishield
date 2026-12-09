"""claimed damage figures on insurance claims (for automatic claim verification)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-07

Adds the farmer's own statement of loss (damaged area and damage level) so the worker can compare it
with the satellite assessment. Both are optional and nullable; existing claims are unaffected. The table
already has RLS, policies and table-level grants (0003), which cover new columns.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("insurance_claims", sa.Column("claimed_affected_area_m2", sa.Numeric(14, 2), nullable=True))
    op.add_column("insurance_claims", sa.Column("claimed_severity", sa.String(16), nullable=True))
    op.create_check_constraint(
        op.f("ck_insurance_claims_claimed_area_nonnegative"),
        "insurance_claims",
        "claimed_affected_area_m2 IS NULL OR claimed_affected_area_m2 >= 0",
    )
    op.create_check_constraint(
        op.f("ck_insurance_claims_claimed_severity_valid"),
        "insurance_claims",
        "claimed_severity IS NULL OR claimed_severity IN ('low', 'moderate', 'high', 'severe')",
    )


def downgrade():
    op.drop_constraint(op.f("ck_insurance_claims_claimed_severity_valid"), "insurance_claims", type_="check")
    op.drop_constraint(op.f("ck_insurance_claims_claimed_area_nonnegative"), "insurance_claims", type_="check")
    op.drop_column("insurance_claims", "claimed_severity")
    op.drop_column("insurance_claims", "claimed_affected_area_m2")
