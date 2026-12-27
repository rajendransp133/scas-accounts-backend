"""performance indexes for the paginated report queries

Two btree indexes to match how the paginated reports actually filter:

- ledgers (semester_number, fee_type) — the fee-status report filters by
  semester and fee type across every student; neither is a leading column of
  uq_ledger_line (which starts at student_id).
- fee_structures (applicable_batch_id) — `resolve_fee_structure` looks batch
  overrides up on every fee accrual; only course_id was indexed.

pg_trgm GIN indexes for the ILIKE '%...%' searches were considered and
deliberately skipped: every search is now bounded by pagination, the scanned
tables are small enough (thousands of rows) that a seq scan is milliseconds,
and CREATE EXTENSION needs privileges not every deployment has.

Revision ID: 8e5f1a9c3d27
Revises: 6c42e87ce8b7
Create Date: 2026-07-13 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '8e5f1a9c3d27'
down_revision: Union[str, Sequence[str], None] = '6c42e87ce8b7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        'ix_ledgers_semester_fee_type', 'ledgers', ['semester_number', 'fee_type']
    )
    op.create_index(
        'ix_fee_structures_applicable_batch_id', 'fee_structures', ['applicable_batch_id']
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_fee_structures_applicable_batch_id', table_name='fee_structures')
    op.drop_index('ix_ledgers_semester_fee_type', table_name='ledgers')
