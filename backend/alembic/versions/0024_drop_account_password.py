"""Drop the local login's password hash

Revision ID: 0024_drop_account_password
Revises: 0023_setup_completed
Create Date: 2026-12-09

Issue #224 (plan §5.2(c), D28).

The local login is gone: everyone signs in through Hydra and Kratos, which
hold the passwords, and the app never sees one. `accounts.password`, the
local login's bcrypt hash, goes with it.

Rolling back: `alembic downgrade 0023_setup_completed` adds the column back,
nullable and empty. The hashes it held are gone for good; NULL is "no local
password", which the local login of 0021–0023 refuses. Anyone who signed in
with one signs in through Kratos.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0024_drop_account_password"
down_revision: Union[str, None] = "0023_setup_completed"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS password")


def downgrade() -> None:
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS password VARCHAR(255)")
