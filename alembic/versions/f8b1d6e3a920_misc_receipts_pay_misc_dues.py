"""misc receipts pay bulk-assigned misc dues

A bulk misc assignment raises a ledger line (a due). Until now that due could
only be settled through a fee receipt (/payments). Misc dues are now collected
through a misc receipt instead: `misc_receipts.ledger_id` links the receipt to
the due it settles, and `v_fee_status` counts active linked misc receipts as
payments on that line — so balances, the advance dues gate and cancellation
keep working exactly as they do for fee receipts.

An ad-hoc misc receipt (fine, ID reissue) keeps `ledger_id = NULL` and stays
outside Due/Paid/Balance, as before.

Revision ID: f8b1d6e3a920
Revises: c4f7a2e9b813
Create Date: 2026-12-26 18:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'f8b1d6e3a920'
down_revision: Union[str, Sequence[str], None] = 'c4f7a2e9b813'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Per-line correlated sums (both indexed on ledger_id) rather than a join +
# GROUP BY: joining receipts AND misc_receipts in one GROUP BY would multiply
# rows, and a pre-aggregated subquery would defeat predicate pushdown on the
# common one-student read.
V_FEE_STATUS = """
CREATE VIEW v_fee_status AS
SELECT
    l.id                                   AS ledger_id,
    l.student_id                           AS student_id,
    l.amount_due                           AS amount_due,
    p.paid::numeric(12,2)                  AS amount_paid,
    (l.amount_due - p.paid)::numeric(12,2) AS balance,
    CASE
        WHEN p.paid = 0 THEN 'unpaid'
        WHEN p.paid < l.amount_due THEN 'partial'
        ELSE 'paid'
    END                                    AS payment_status
FROM ledgers l
CROSS JOIN LATERAL (
    SELECT
        COALESCE((SELECT SUM(r.amount_paid) FROM receipts r
                  WHERE r.ledger_id = l.id AND r.status = 'active'), 0)
      + COALESCE((SELECT SUM(m.amount) FROM misc_receipts m
                  WHERE m.ledger_id = l.id AND m.status = 'active'), 0)
        AS paid
) p
"""

V_FEE_STATUS_OLD = """
CREATE VIEW v_fee_status AS
SELECT
    l.id                AS ledger_id,
    l.student_id        AS student_id,
    l.amount_due        AS amount_due,
    COALESCE(SUM(r.amount_paid) FILTER (WHERE r.status = 'active'), 0)::numeric(12,2)
                        AS amount_paid,
    (l.amount_due - COALESCE(SUM(r.amount_paid) FILTER (WHERE r.status = 'active'), 0))::numeric(12,2)
                        AS balance,
    CASE
        WHEN COALESCE(SUM(r.amount_paid) FILTER (WHERE r.status = 'active'), 0) = 0
            THEN 'unpaid'
        WHEN COALESCE(SUM(r.amount_paid) FILTER (WHERE r.status = 'active'), 0) < l.amount_due
            THEN 'partial'
        ELSE 'paid'
    END                 AS payment_status
FROM ledgers l
LEFT JOIN receipts r ON r.ledger_id = l.id
GROUP BY l.id, l.student_id, l.amount_due
"""


def upgrade() -> None:
    op.add_column(
        "misc_receipts", sa.Column("ledger_id", sa.String(length=36), nullable=True)
    )
    op.create_foreign_key(
        "fk_misc_receipts_ledger", "misc_receipts", "ledgers", ["ledger_id"], ["id"]
    )
    op.create_index("ix_misc_receipts_ledger_id", "misc_receipts", ["ledger_id"])

    op.execute("DROP VIEW v_fee_status")
    op.execute(V_FEE_STATUS)


def downgrade() -> None:
    """Refuses rather than silently dropping payments off balances."""
    bind = op.get_bind()
    in_use = bind.execute(
        sa.text("SELECT 1 FROM misc_receipts WHERE ledger_id IS NOT NULL LIMIT 1")
    ).first()
    if in_use is not None:
        raise RuntimeError(
            "Misc receipts are settling misc dues — refusing to downgrade."
        )
    op.execute("DROP VIEW v_fee_status")
    op.execute(V_FEE_STATUS_OLD)
    op.drop_index("ix_misc_receipts_ledger_id", table_name="misc_receipts")
    op.drop_constraint("fk_misc_receipts_ledger", "misc_receipts", type_="foreignkey")
    op.drop_column("misc_receipts", "ledger_id")
