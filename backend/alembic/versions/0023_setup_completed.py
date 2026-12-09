"""First-run setup ends at the sys-admin's first sign-in

Revision ID: 0023_setup_completed
Revises: 0022_kratos_events
Create Date: 2026-12-09

Issue #223 (plan §3.8, D29).

`system_config.setup_completed_at`: the sys-admin has signed in through
Kratos for the first time. Until then the system is "claimed": the setup
token still works, so a lost code or a mistyped email can be fixed without
shell access, and only `/setup/*` and `/auth/*` are open.
`initialized_at` keeps marking the claim.

A system initialized before this revision was set up by the old wizard,
which signed the sys-admin in itself. It counts as complete, so it keeps
working: `setup_completed_at` takes the value of `initialized_at`.

Rolling back: `alembic downgrade 0022_kratos_events` drops the column. A
system that was only claimed then reads as initialized.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0023_setup_completed"
down_revision: Union[str, None] = "0022_kratos_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE system_config ADD COLUMN IF NOT EXISTS setup_completed_at TIMESTAMPTZ"
    )
    op.execute(
        "UPDATE system_config SET setup_completed_at = initialized_at "
        "WHERE initialized_at IS NOT NULL AND setup_completed_at IS NULL"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE system_config DROP COLUMN IF EXISTS setup_completed_at")
