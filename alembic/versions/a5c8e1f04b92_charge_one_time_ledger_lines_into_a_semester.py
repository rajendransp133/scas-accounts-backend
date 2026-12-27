"""charge one-time ledger lines into a semester

Admission, dropout-processing and bulk misc ledger lines used to carry
semester NULL. They are now charged into the student's current semester, so
backfill the existing rows: admission -> Sem 1 (it is charged at admission),
dropout processing and misc -> the student's current semester.

Fee *structures* for one-time fees keep semester NULL — they are still priced
once per course.

Revision ID: a5c8e1f04b92
Revises: e4a7c9d2f813
Create Date: 2026-10-23

"""
from typing import Sequence, Union

from alembic import op


revision: str = 'a5c8e1f04b92'
down_revision: Union[str, Sequence[str], None] = 'e4a7c9d2f813'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE ledgers SET semester_number = 1 "
        "WHERE semester_number IS NULL AND fee_type = 'admission'"
    )
    op.execute(
        "UPDATE ledgers l SET semester_number = s.current_semester "
        "FROM students s "
        "WHERE l.student_id = s.id AND l.semester_number IS NULL "
        "AND l.fee_type IN ('dropout_processing', 'misc')"
    )


def downgrade() -> None:
    # These three fee types were always semester NULL before this revision.
    op.execute(
        "UPDATE ledgers SET semester_number = NULL "
        "WHERE fee_type IN ('admission', 'dropout_processing', 'misc')"
    )
