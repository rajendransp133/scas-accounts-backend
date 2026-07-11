"""feature batch: fee-types master table, mandatory personal fields, derived
batch years, misc-receipt concession, new course levels, roll-number-generated
audit action

Revision ID: f2a8b3c14d90
Revises: d19f8ee8358f
Create Date: 2026-07-11 19:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f2a8b3c14d90'
down_revision: Union[str, Sequence[str], None] = 'd19f8ee8358f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Seed data for the new `fee_types` master table — exactly the 8 codes the
# closed Literal used to enumerate. `admission` / `dropout_processing` are
# `protected`: the lifecycle workflows hard-code those two codes as one-time.
FEE_TYPE_SEED = (
    ("admission", "Admission", True, True),
    ("tuition", "Tuition", False, False),
    ("lab", "Lab", False, False),
    ("exam", "Exam", False, False),
    ("library", "Library", False, False),
    ("hostel", "Hostel", False, False),
    ("transport", "Transport", False, False),
    ("dropout_processing", "Dropout Processing", True, True),
)


def upgrade() -> None:
    """Upgrade schema."""

    # --- fee types become a master table, not a closed CHECK -------------
    op.create_table(
        'fee_types',
        sa.Column('code', sa.String(length=32), nullable=False),
        sa.Column('label', sa.String(length=60), nullable=False),
        sa.Column('is_one_time', sa.Boolean(), nullable=False),
        sa.Column('protected', sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint('code'),
    )

    fee_types = sa.table(
        'fee_types',
        sa.column('code', sa.String),
        sa.column('label', sa.String),
        sa.column('is_one_time', sa.Boolean),
        sa.column('protected', sa.Boolean),
    )
    op.bulk_insert(
        fee_types,
        [
            {"code": code, "label": label, "is_one_time": one_time, "protected": protected}
            for code, label, one_time, protected in FEE_TYPE_SEED
        ],
    )

    op.drop_constraint('ck_fee_structures_type', 'fee_structures', type_='check')
    op.create_foreign_key(
        'fk_fee_structures_fee_type', 'fee_structures', 'fee_types', ['fee_type'], ['code']
    )
    op.drop_constraint('ck_ledgers_type', 'ledgers', type_='check')
    op.create_foreign_key('fk_ledgers_fee_type', 'ledgers', 'fee_types', ['fee_type'], ['code'])

    # --- course levels: UG / PG / B.Ed / NCVERT (Diploma dropped) --------
    op.drop_constraint('ck_courses_level', 'courses', type_='check')
    op.create_check_constraint(
        'ck_courses_level', 'courses', "level IN ('UG', 'PG', 'B.Ed', 'NCVERT')"
    )

    # --- personal data on a student is mandatory except email ------------
    # Backfill a placeholder into any pre-existing row missing one of these,
    # so tightening to NOT NULL does not fail on data admitted before this
    # revision — the office can correct the placeholder via "Edit Details".
    op.execute("UPDATE students SET phone = 'Not provided' WHERE phone IS NULL")
    op.execute("UPDATE students SET date_of_birth = '2000-01-01' WHERE date_of_birth IS NULL")
    op.execute("UPDATE students SET gender = 'other' WHERE gender IS NULL")
    op.execute("UPDATE students SET address = 'Not provided' WHERE address IS NULL")
    op.execute("UPDATE students SET guardian_name = 'Not provided' WHERE guardian_name IS NULL")
    op.execute("UPDATE students SET guardian_phone = 'Not provided' WHERE guardian_phone IS NULL")

    op.alter_column('students', 'phone', existing_type=sa.String(length=32), nullable=False)
    op.alter_column('students', 'date_of_birth', existing_type=sa.Date(), nullable=False)
    op.alter_column('students', 'gender', existing_type=sa.String(length=16), nullable=False)
    op.alter_column('students', 'address', existing_type=sa.Text(), nullable=False)
    op.alter_column(
        'students', 'guardian_name', existing_type=sa.String(length=120), nullable=False
    )
    op.alter_column(
        'students', 'guardian_phone', existing_type=sa.String(length=32), nullable=False
    )
    op.drop_constraint('ck_students_gender', 'students', type_='check')
    op.create_check_constraint(
        'ck_students_gender', 'students', "gender IN ('male', 'female', 'other')"
    )

    # --- misc receipts: a stored, netted-out concession ------------------
    op.add_column(
        'misc_receipts',
        sa.Column('concession', sa.Numeric(precision=12, scale=2), nullable=True),
    )
    op.execute("UPDATE misc_receipts SET concession = 0")
    op.alter_column('misc_receipts', 'concession', nullable=False)

    # --- audit: concession + roll-number-generation actions --------------
    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint(
        'ck_audit_action',
        'audit_log',
        "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
        "'dropout_initiated', 'fee_waived', 'fee_receipt_cancelled', "
        "'misc_receipt_cancelled', 'concession_granted', 'roll_numbers_generated')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('ck_audit_action', 'audit_log', type_='check')
    op.create_check_constraint(
        'ck_audit_action',
        'audit_log',
        "action IN ('student_updated', 'admission_cancelled', 'promoted', 'graduated', "
        "'dropout_initiated', 'fee_waived', 'fee_receipt_cancelled', 'misc_receipt_cancelled')",
    )

    op.drop_column('misc_receipts', 'concession')

    op.drop_constraint('ck_students_gender', 'students', type_='check')
    op.create_check_constraint(
        'ck_students_gender', 'students', "gender IS NULL OR gender IN ('male', 'female', 'other')"
    )
    op.alter_column('students', 'guardian_phone', existing_type=sa.String(length=32), nullable=True)
    op.alter_column('students', 'guardian_name', existing_type=sa.String(length=120), nullable=True)
    op.alter_column('students', 'address', existing_type=sa.Text(), nullable=True)
    op.alter_column('students', 'gender', existing_type=sa.String(length=16), nullable=True)
    op.alter_column('students', 'date_of_birth', existing_type=sa.Date(), nullable=True)
    op.alter_column('students', 'phone', existing_type=sa.String(length=32), nullable=True)

    op.drop_constraint('ck_courses_level', 'courses', type_='check')
    op.create_check_constraint('ck_courses_level', 'courses', "level IN ('UG', 'PG', 'Diploma')")

    op.drop_constraint('fk_ledgers_fee_type', 'ledgers', type_='foreignkey')
    op.create_check_constraint(
        'ck_ledgers_type',
        'ledgers',
        "fee_type IN ('admission', 'tuition', 'lab', 'exam', 'library', 'hostel', "
        "'transport', 'dropout_processing')",
    )
    op.drop_constraint('fk_fee_structures_fee_type', 'fee_structures', type_='foreignkey')
    op.create_check_constraint(
        'ck_fee_structures_type',
        'fee_structures',
        "fee_type IN ('admission', 'tuition', 'lab', 'exam', 'library', 'hostel', "
        "'transport', 'dropout_processing')",
    )

    op.drop_table('fee_types')
