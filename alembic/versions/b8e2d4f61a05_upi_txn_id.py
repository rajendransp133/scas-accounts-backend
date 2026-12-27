"""upi transaction reference on receipts

Revision ID: b8e2d4f61a05
Revises: a5c8e1f04b92
Create Date: 2026-10-24 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b8e2d4f61a05'
down_revision: Union[str, Sequence[str], None] = 'a5c8e1f04b92'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Nullable: cash receipts and every UPI receipt before this revision have none.
    # "Required when mode == upi" is enforced in services/payments.py.
    op.add_column('receipts', sa.Column('upi_txn_id', sa.String(length=64), nullable=True))
    op.add_column('misc_receipts', sa.Column('upi_txn_id', sa.String(length=64), nullable=True))
    # Fee receipts store one row per line, all sharing a reference, so only a
    # lookup index here; the service enforces cross-receipt uniqueness.
    op.create_index(
        'ix_receipts_upi_txn_id', 'receipts', ['upi_txn_id'],
        postgresql_where=sa.text('upi_txn_id IS NOT NULL'),
    )
    op.create_index(
        'uq_misc_receipts_upi_txn_id', 'misc_receipts', ['upi_txn_id'], unique=True,
        postgresql_where=sa.text("upi_txn_id IS NOT NULL AND status = 'active'"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('uq_misc_receipts_upi_txn_id', table_name='misc_receipts')
    op.drop_index('ix_receipts_upi_txn_id', table_name='receipts')
    op.drop_column('misc_receipts', 'upi_txn_id')
    op.drop_column('receipts', 'upi_txn_id')
