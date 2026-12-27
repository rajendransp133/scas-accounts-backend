"""misc fee types master + typed misc receipts

Revision ID: b3d9f4a17c25
Revises: 8e5f1a9c3d27
Create Date: 2026-07-14 12:00:00.000000

"""
import re
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b3d9f4a17c25'
down_revision: Union[str, Sequence[str], None] = '8e5f1a9c3d27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _slug(label: str, taken: set[str]) -> str:
    """A stable code for a legacy free-text label, deduped with suffixes."""
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:32] or "misc"
    code = base
    n = 2
    while code in taken:
        suffix = f"_{n}"
        code = base[: 32 - len(suffix)] + suffix
        n += 1
    taken.add(code)
    return code


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "misc_fee_types",
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("label", sa.String(length=60), nullable=False),
        sa.PrimaryKeyConstraint("code"),
    )
    # Nullable: legacy rows keep working if a backfilled type is ever missing,
    # and `fee_label` stays the NOT NULL display snapshot either way.
    op.add_column(
        "misc_receipts",
        sa.Column("misc_fee_type_code", sa.String(length=32), nullable=True),
    )
    op.create_foreign_key(
        "fk_misc_receipts_misc_fee_type_code",
        "misc_receipts",
        "misc_fee_types",
        ["misc_fee_type_code"],
        ["code"],
    )
    op.create_index(
        "ix_misc_receipts_misc_fee_type_code",
        "misc_receipts",
        ["misc_fee_type_code"],
    )

    # Backfill: every distinct legacy free-text label becomes a master row, and
    # its receipts point at it — so day one, no receipt is untyped.
    conn = op.get_bind()
    labels = [
        row[0]
        for row in conn.execute(
            sa.text("SELECT DISTINCT fee_label FROM misc_receipts ORDER BY fee_label")
        )
    ]
    taken: set[str] = set()
    for label in labels:
        code = _slug(label, taken)
        conn.execute(
            sa.text("INSERT INTO misc_fee_types (code, label) VALUES (:code, :label)"),
            {"code": code, "label": label[:60]},
        )
        conn.execute(
            sa.text(
                "UPDATE misc_receipts SET misc_fee_type_code = :code"
                " WHERE fee_label = :label"
            ),
            {"code": code, "label": label},
        )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_misc_receipts_misc_fee_type_code", table_name="misc_receipts")
    op.drop_constraint(
        "fk_misc_receipts_misc_fee_type_code", "misc_receipts", type_="foreignkey"
    )
    op.drop_column("misc_receipts", "misc_fee_type_code")
    op.drop_table("misc_fee_types")
