"""teachers table; student aadhaar + reference teacher

Revision ID: c1f6a8b42d73
Revises: 3b7d5c22e1a4
Create Date: 2026-07-12 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c1f6a8b42d73'
down_revision: Union[str, Sequence[str], None] = '3b7d5c22e1a4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'teachers',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('dept_id', sa.String(length=36), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('phone', sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(['dept_id'], ['departments.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_teachers_dept_id'), 'teachers', ['dept_id'], unique=False)

    # Both nullable: students admitted before this revision have neither.
    op.add_column('students', sa.Column('aadhaar_no', sa.String(length=12), nullable=True))
    op.add_column('students', sa.Column('ref_teacher_id', sa.String(length=36), nullable=True))
    op.create_foreign_key(
        'fk_students_ref_teacher_id_teachers', 'students', 'teachers',
        ['ref_teacher_id'], ['id'],
    )
    op.create_index(
        op.f('ix_students_ref_teacher_id'), 'students', ['ref_teacher_id'], unique=False
    )
    # Partial unique: a cancelled admission releases its Aadhaar so the same
    # person can be re-admitted; anyone else holding the number blocks.
    op.execute(
        "CREATE UNIQUE INDEX uq_students_aadhaar ON students (aadhaar_no) "
        "WHERE status <> 'admission_cancelled'"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP INDEX uq_students_aadhaar")
    op.drop_index(op.f('ix_students_ref_teacher_id'), table_name='students')
    op.drop_constraint('fk_students_ref_teacher_id_teachers', 'students', type_='foreignkey')
    op.drop_column('students', 'ref_teacher_id')
    op.drop_column('students', 'aadhaar_no')
    op.drop_index(op.f('ix_teachers_dept_id'), table_name='teachers')
    op.drop_table('teachers')
