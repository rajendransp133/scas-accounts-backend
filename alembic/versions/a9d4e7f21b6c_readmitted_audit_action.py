"""re-admission: `readmitted` audit action

Revision ID: a9d4e7f21b6c
Revises: c1f6a8b42d73
Create Date: 2026-07-12 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'a9d4e7f21b6c'
down_revision: Union[str, Sequence[str], None] = 'c1f6a8b42d73'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint(
        'ck_audit_action',
        'audit_log',
        "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
        "'dropout_initiated', 'readmitted', 'fee_waived', 'fee_receipt_cancelled', "
        "'misc_receipt_cancelled', 'concession_granted', 'roll_numbers_generated', "
        "'college_fee_applied')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint(
        'ck_audit_action',
        'audit_log',
        "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
        "'dropout_initiated', 'fee_waived', 'fee_receipt_cancelled', "
        "'misc_receipt_cancelled', 'concession_granted', 'roll_numbers_generated', "
        "'college_fee_applied')",
    )
