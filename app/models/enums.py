"""The domain's closed value sets — the single source for both the SQLAlchemy
CHECK constraints and the Pydantic Literal types. Mirrors `frontend/lib/types.ts`.

These are VARCHAR + CHECK rather than native Postgres enums: the domain will grow
new fee types and statuses, and widening a CHECK is one line in a migration where
a native enum needs ALTER TYPE gymnastics.
"""

ROLES = ("admin", "accounts")

COURSE_LEVELS = ("UG", "PG", "B.Ed", "NCVERT")

STUDENT_STATUSES = (
    "provisional",
    "active",
    "admission_cancelled",
    "dropout_initiated",
    "dropout_cleared",
    "dropout_pending_dues",
    "graduated",
)

GENDERS = ("male", "female", "other")

# The dropout leg of STUDENT_STATUSES — reporting uses this to offer an
# "outstanding excluding dropouts" figure alongside the everything-included
# default (invariant #7: dropouts stay in reports; this is an *extra* cut,
# not a replacement).
DROPOUT_STATUSES = (
    "dropout_initiated",
    "dropout_cleared",
    "dropout_pending_dues",
)

# Fee types used to be this closed tuple. They are now rows in `fee_types`
# (a master table, editable under Masters), enforced by a foreign key from
# `fee_structures.fee_type` / `ledgers.fee_type` rather than a CHECK. This is
# the seed data for that table (code, label, is_one_time, protected) — see the
# migration that creates `fee_types`. `admission` and `dropout_processing` are
# `protected`: the workflows in `services/lifecycle.py` hard-code those two
# codes, so they can never be deleted or have their one-time flag flipped.
DEFAULT_FEE_TYPES = (
    ("admission", "Admission", True, True),
    ("tuition", "Tuition", False, False),
    ("lab", "Lab", False, False),
    ("exam", "Exam", False, False),
    ("library", "Library", False, False),
    ("hostel", "Hostel", False, False),
    ("transport", "Transport", False, False),
    ("dropout_processing", "Dropout Processing", True, True),
    ("misc", "Miscellaneous", True, True),
)

# The fee type every bulk-assigned misc charge lands on (`services/misc_charges.py`).
# Protected like the lifecycle built-ins, and never allowed a fee structure: its
# ledger lines point at a `misc_fee_assignments` row instead, so it can never
# accrue on the semester ladder.
MISC_CHARGE_FEE_TYPE = "misc"

MISC_ASSIGNMENT_STATUSES = ("active", "cancelled")

# The decisions that need a justification picked from an owner-defined list (`reasons`).
REASON_KINDS = ("promotion_override", "transfer", "readmit")

PAYMENT_MODES = ("cash", "upi")

RECEIPT_STATUSES = ("active", "cancelled")

LEDGER_STATUSES = ("unpaid", "partial", "paid")

AUDIT_ACTIONS = (
    "student_updated",
    "admission_cancelled",
    "promoted",
    "graduated",
    "dropout_initiated",
    "readmitted",
    "fee_waived",
    "fee_receipt_cancelled",
    "misc_receipt_cancelled",
    "concession_granted",
    "roll_numbers_generated",
    "college_fee_applied",
    "cancellation_requested",
    "cancellation_rejected",
    "misc_fee_assigned",
    "misc_assignment_cancelled",
    "promoted_with_dues",
    "course_transferred",
    "transfer_credit",
)

# The cancel-with-approval workflow: accounts staff request, the owner decides.
# Approval needs no audit action of its own — approving runs the existing
# cancel service, which already writes fee/misc_receipt_cancelled.
CANCELLATION_KINDS = ("fee", "misc")
CANCELLATION_STATUSES = ("pending", "approved", "rejected")

# Statuses that `reconcile_dropout_status` must never touch. A graduate can still
# owe money; without this guard, settling their leftover dues would silently
# reclassify them as a dropout.
RECONCILE_EXEMPT_STATUSES = (
    "active",
    "provisional",
    "admission_cancelled",
    "graduated",
)


def sql_in(values: tuple[str, ...]) -> str:
    """Render a value tuple as the body of a CHECK ... IN (...) constraint."""
    return ", ".join(f"'{v}'" for v in values)
