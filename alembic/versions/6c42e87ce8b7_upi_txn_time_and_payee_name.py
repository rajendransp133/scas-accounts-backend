"""upi txn time and payee name on receipts

Revision ID: 6c42e87ce8b7
Revises: a9d4e7f21b6c
Create Date: 2026-07-12 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '6c42e87ce8b7'
down_revision: Union[str, Sequence[str], None] = 'a9d4e7f21b6c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Both nullable: cash receipts, and every row before this revision, have
    # neither. "Required when mode == upi" is enforced in services/payments.py.
    op.add_column('receipts', sa.Column('upi_txn_time', sa.DateTime(timezone=True), nullable=True))
    op.add_column('receipts', sa.Column('upi_payee_name', sa.String(length=120), nullable=True))
    op.add_column('misc_receipts', sa.Column('upi_txn_time', sa.DateTime(timezone=True), nullable=True))
    op.add_column('misc_receipts', sa.Column('upi_payee_name', sa.String(length=120), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('misc_receipts', 'upi_payee_name')
    op.drop_column('misc_receipts', 'upi_txn_time')
    op.drop_column('receipts', 'upi_payee_name')
    op.drop_column('receipts', 'upi_txn_time')
