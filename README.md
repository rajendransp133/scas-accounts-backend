# SCAS Accounts — API

FastAPI + PostgreSQL backend for the college admission & fee-management app. It
owns **all** business logic; the Next.js frontend in `../frontend` is a
presentation layer.

## Setup

Requires Python 3.13+, [uv](https://docs.astral.sh/uv/), and a running PostgreSQL.

```bash
cd backend
uv venv
uv sync

cp .env.example .env          # then edit DATABASE_URL / JWT_SECRET

# create the database if it doesn't exist (note the hyphens — quote the identifier)
psql -U postgres -c 'CREATE DATABASE "scas-accounts-app"'

uv run alembic upgrade head   # schema + the v_fee_status view
uv run python -m app.cli seed # creates the owner login: admin / admin123
uv run uvicorn app.main:app --reload
```

API docs: <http://localhost:8000/docs>

### Demo dataset

`seed` is intentionally minimal — one admin login, nothing else. For a full
dataset to develop or demo against, `seed-demo` wipes the database and rebuilds
6 departments, 30 courses (UG/PG/B.Ed/NCVERT), 6 intake-year batches per course
and 5,000 students spread across every lifecycle and payment scenario the app
supports — provisional admissions, cancellations, active students at every
payment state, graduates (paid and with dues), dropouts (pending and cleared),
readmissions, cash/UPI payments, concessions and cancelled receipts:

```bash
uv run python -m app.cli seed-demo --reset
uv run python -m app.cli seed-demo --reset --students 500   # a quicker subset for a smoke test
```

It writes through the same services the API routers use — nothing here
bypasses a business rule — so it takes a few minutes to run. `--reset` is
required; it truncates every operational table first (see `app/seed/demo.py`
for the exact list) and is only meant for a dev database, never production.

## Tests

```bash
uv run pytest
```

The suite runs the real migrations against `TEST_DATABASE_URL`, so the schema under
test is the one Alembic actually produces — view and constraints included.

## Design notes

**Payment status is a view, not a column.** `v_fee_status` recomputes
`amount_paid` / `balance` / `payment_status` from `amount_due − Σ(active receipts)`
on every read. Cancelling a receipt or waiving a fee therefore cannot leave a
stale status behind, and a soft-cancel restores the balance for free.

**Generated numbers are minted under a row lock.** Application, roll and receipt
numbers come from `services/sequences.py`, which takes a `counters` row with
`SELECT ... FOR UPDATE` inside the caller's transaction. The naive `max + 1` this
replaces hands two concurrent cashiers the same receipt number; a rolled-back
admission also doesn't burn a number. Unique constraints are the backstop.

**One request is one transaction.** `get_db` commits on success and rolls back on
any exception, so a workflow can never half-apply — a payment whose second line
overpays leaves the first line uncommitted.

**The actor comes from the JWT.** Workflows take no `actor_id` argument, so a
client cannot tell the audit log who it was.

**Ordering is load-bearing in `initiate_dropout`.** Waivers are applied *before*
the one-time `dropout_processing` fee is raised, so that fee can never be caught
in a write-off. It is charged on the way out and is not waivable.

**Nothing is hard-deleted.** Receipts are soft-cancelled, and every row sharing a
`receipt_no` is voided together — the receipt, not the line, is the unit the
student was handed.

## Layout

```
app/
  core/       config, db session, JWT/bcrypt, RBAC deps, error envelope
  models/     SQLAlchemy — 11 tables + counters; views.py maps v_fee_status
  schemas/    Pydantic v2 — mirrors frontend/lib/types.ts
  services/   ALL business logic (sequences, fees, lifecycle, payments, queries)
  routers/    HTTP surface only — no rules live here
  seed/       demo dataset builder for `seed-demo` (masters, students, name pools)
  cli.py      `seed`, `seed-demo`
alembic/      migrations (the view is created in the initial revision)
tests/        89 tests, one per invariant
```
