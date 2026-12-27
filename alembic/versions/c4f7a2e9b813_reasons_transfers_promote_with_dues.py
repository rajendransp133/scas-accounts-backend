"""reasons master, course transfers, promote-with-dues audit actions

Revision ID: c4f7a2e9b813
Revises: b8e2d4f61a05
Create Date: 2026-10-24 15:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.core.ids import uid


# revision identifiers, used by Alembic.
revision: str = 'c4f7a2e9b813'
down_revision: Union[str, Sequence[str], None] = 'b8e2d4f61a05'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

AUDIT_BEFORE = (
    "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
    "'dropout_initiated', 'readmitted', 'fee_waived', 'fee_receipt_cancelled', "
    "'misc_receipt_cancelled', 'concession_granted', 'roll_numbers_generated', "
    "'college_fee_applied', 'cancellation_requested', 'cancellation_rejected', "
    "'misc_fee_assigned', 'misc_assignment_cancelled')"
)
AUDIT_AFTER = AUDIT_BEFORE[:-1] + ", 'promoted_with_dues', 'course_transferred', 'transfer_credit')"

DEFAULT_REASONS = (
    ("promotion_override", "Fee extension granted"),
    ("promotion_override", "Awaiting scholarship"),
    ("promotion_override", "Awaiting government reimbursement"),
    ("promotion_override", "Instalment plan agreed"),
    ("transfer", "Student request"),
    ("transfer", "Course discontinued"),
    ("readmit", "Resumed after a break"),
    ("readmit", "Medical leave ended"),
)


def upgrade() -> None:
    """Upgrade schema."""
    reasons = op.create_table(
        'reasons',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('label', sa.String(length=120), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('promotion_override', 'transfer', 'readmit')", name='ck_reasons_kind'
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('kind', 'label', name='uq_reasons_kind_label'),
    )
    op.create_index(op.f('ix_reasons_kind'), 'reasons', ['kind'], unique=False)
    op.bulk_insert(
        reasons,
        [{'id': uid(), 'kind': k, 'label': label, 'active': True} for k, label in DEFAULT_REASONS],
    )

    op.create_table(
        'student_transfers',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('student_id', sa.String(length=36), nullable=False),
        sa.Column('from_batch_id', sa.String(length=36), nullable=False),
        sa.Column('to_batch_id', sa.String(length=36), nullable=False),
        sa.Column('from_semester', sa.Integer(), nullable=False),
        sa.Column('to_semester', sa.Integer(), nullable=False),
        sa.Column('reason_id', sa.String(length=36), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('credit_applied', sa.Numeric(12, 2), nullable=False),
        sa.Column('new_charged', sa.Numeric(12, 2), nullable=False),
        sa.Column('surplus', sa.Numeric(12, 2), nullable=False),
        sa.Column('created_by', sa.String(length=36), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            'credit_applied >= 0 AND new_charged >= 0 AND surplus >= 0', name='ck_transfers_amounts'
        ),
        sa.ForeignKeyConstraint(['student_id'], ['students.id']),
        sa.ForeignKeyConstraint(['from_batch_id'], ['batches.id']),
        sa.ForeignKeyConstraint(['to_batch_id'], ['batches.id']),
        sa.ForeignKeyConstraint(['reason_id'], ['reasons.id']),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_student_transfers_student_id'), 'student_transfers', ['student_id'], unique=False
    )

    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint('ck_audit_action', 'audit_log', AUDIT_AFTER)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint('ck_audit_action', 'audit_log', AUDIT_BEFORE)
    op.drop_index(op.f('ix_student_transfers_student_id'), table_name='student_transfers')
    op.drop_table('student_transfers')
    op.drop_index(op.f('ix_reasons_kind'), table_name='reasons')
    op.drop_table('reasons')
