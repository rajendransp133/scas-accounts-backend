"""bulk misc fee assignments: misc dues as ledger lines

A misc fee charged to a set of students is a *due*, so it lives where every
other due lives — a `ledgers` row, read through `v_fee_status`. The line points
at a `misc_fee_assignments` header instead of a fee structure.

Revision ID: e4a7c9d2f813
Revises: d7e2c5b98f41
Create Date: 2026-10-22 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'e4a7c9d2f813'
down_revision: Union[str, Sequence[str], None] = 'd7e2c5b98f41'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "misc_fee_assignments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("misc_fee_type_code", sa.String(length=32), nullable=False),
        sa.Column("fee_label", sa.String(length=120), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("filters", postgresql.JSONB(), nullable=False),
        sa.Column("student_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled_by", sa.String(length=36), nullable=True),
        sa.Column("cancelled_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("amount > 0", name="ck_misc_assignments_amount"),
        sa.CheckConstraint(
            "status IN ('active', 'cancelled')", name="ck_misc_assignments_status"
        ),
        sa.ForeignKeyConstraint(["misc_fee_type_code"], ["misc_fee_types.code"]),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["cancelled_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_misc_fee_assignments_misc_fee_type_code",
        "misc_fee_assignments",
        ["misc_fee_type_code"],
    )
    op.create_index(
        "ix_misc_fee_assignments_created_at", "misc_fee_assignments", ["created_at"]
    )

    # --- ledgers: a line comes from a structure OR a misc assignment ------
    op.add_column(
        "ledgers", sa.Column("misc_assignment_id", sa.String(length=36), nullable=True)
    )
    op.create_foreign_key(
        "fk_ledgers_misc_assignment",
        "ledgers",
        "misc_fee_assignments",
        ["misc_assignment_id"],
        ["id"],
    )
    op.create_index("ix_ledgers_misc_assignment_id", "ledgers", ["misc_assignment_id"])
    op.alter_column("ledgers", "fee_structure_id", nullable=True)
    op.create_check_constraint(
        "ck_ledgers_source",
        "ledgers",
        "(fee_structure_id IS NULL) <> (misc_assignment_id IS NULL)",
    )
    op.drop_constraint("uq_ledger_line", "ledgers", type_="unique")
    op.create_unique_constraint(
        "uq_ledger_line",
        "ledgers",
        ["student_id", "semester_number", "fee_type", "misc_assignment_id"],
        postgresql_nulls_not_distinct=True,
    )

    # --- the built-in `misc` fee type: protected, one-time ----------------
    op.execute(
        "INSERT INTO fee_types (code, label, is_one_time, protected) "
        "VALUES ('misc', 'Miscellaneous', true, true) "
        "ON CONFLICT (code) DO UPDATE SET is_one_time = true, protected = true"
    )

    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint(
        'ck_audit_action',
        'audit_log',
        "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
        "'dropout_initiated', 'readmitted', 'fee_waived', 'fee_receipt_cancelled', "
        "'misc_receipt_cancelled', 'concession_granted', 'roll_numbers_generated', "
        "'college_fee_applied', 'cancellation_requested', 'cancellation_rejected', "
        "'misc_fee_assigned', 'misc_assignment_cancelled')",
    )


def downgrade() -> None:
    """Downgrade schema.

    Refuses rather than deleting money: once a misc line exists, receipts may
    hang off it, and nothing in this system is ever hard-deleted."""
    bind = op.get_bind()
    in_use = bind.execute(
        sa.text("SELECT 1 FROM ledgers WHERE misc_assignment_id IS NOT NULL LIMIT 1")
    ).first()
    if in_use is not None:
        raise RuntimeError(
            "Misc fee assignments have raised ledger lines — refusing to downgrade."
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

    op.execute(
        "DELETE FROM fee_types WHERE code = 'misc' "
        "AND NOT EXISTS (SELECT 1 FROM ledgers WHERE fee_type = 'misc') "
        "AND NOT EXISTS (SELECT 1 FROM fee_structures WHERE fee_type = 'misc')"
    )

    op.drop_constraint("uq_ledger_line", "ledgers", type_="unique")
    op.create_unique_constraint(
        "uq_ledger_line",
        "ledgers",
        ["student_id", "semester_number", "fee_type"],
        postgresql_nulls_not_distinct=True,
    )
    op.drop_constraint("ck_ledgers_source", "ledgers", type_="check")
    op.alter_column("ledgers", "fee_structure_id", nullable=False)
    op.drop_index("ix_ledgers_misc_assignment_id", table_name="ledgers")
    op.drop_constraint("fk_ledgers_misc_assignment", "ledgers", type_="foreignkey")
    op.drop_column("ledgers", "misc_assignment_id")

    op.drop_index("ix_misc_fee_assignments_created_at", table_name="misc_fee_assignments")
    op.drop_index(
        "ix_misc_fee_assignments_misc_fee_type_code", table_name="misc_fee_assignments"
    )
    op.drop_table("misc_fee_assignments")
