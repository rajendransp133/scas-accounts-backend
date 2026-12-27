"""cancellation requests + the two request-flow audit actions

Revision ID: d7e2c5b98f41
Revises: b3d9f4a17c25
Create Date: 2026-07-14 12:30:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'd7e2c5b98f41'
down_revision: Union[str, Sequence[str], None] = 'b3d9f4a17c25'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "cancellation_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("receipt_no", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("requested_by", sa.String(length=36), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(length=36), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decline_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("kind IN ('fee', 'misc')", name="ck_cancellation_kind"),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_cancellation_status",
        ),
        sa.ForeignKeyConstraint(["requested_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["decided_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_cancellation_requests_receipt_no", "cancellation_requests", ["receipt_no"]
    )
    # One PENDING request per receipt — decided ones stay behind as history.
    op.create_index(
        "uq_cancellation_pending",
        "cancellation_requests",
        ["kind", "receipt_no"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint(
        'ck_audit_action',
        'audit_log',
        "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
        "'dropout_initiated', 'readmitted', 'fee_waived', 'fee_receipt_cancelled', "
        "'misc_receipt_cancelled', 'concession_granted', 'roll_numbers_generated', "
        "'college_fee_applied', 'cancellation_requested', 'cancellation_rejected')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint(
        'ck_audit_action',
        'audit_log',
        "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
        "'dropout_initiated', 'readmitted', 'fee_waived', 'fee_receipt_cancelled', "
        "'misc_receipt_cancelled', 'concession_granted', 'roll_numbers_generated', "
        "'college_fee_applied')",
    )
    op.drop_index("uq_cancellation_pending", table_name="cancellation_requests")
    op.drop_index(
        "ix_cancellation_requests_receipt_no", table_name="cancellation_requests"
    )
    op.drop_table("cancellation_requests")
