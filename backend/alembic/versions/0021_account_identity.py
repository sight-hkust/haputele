"""accounts link to their Kratos identity

Revision ID: 0021_account_identity
Revises: 0020_account_email
Create Date: 2026-12-09

Issue #220 (plan §3.3, §5.2(e)). Every account created from now on has a
Kratos identity, which holds its password; the app never sees one (D28).

- `kratos_identity_id`: the identity's UUID, unique. NULL on rows created
  before this revision, and on a rejected doctor's tombstone, whose identity
  is deleted.
- `setup_code_issued_at`, `setup_code_expires_at`: an operating account is
  "awaiting setup" from the moment it's given a setup code until it sets a
  password. The Kratos webhook (#222) clears them.
- `password` becomes nullable: NULL means the account has no app password,
  so the local login (deleted in #224) refuses it.

Schema only, like 0020.

Rolling back: `alembic downgrade 0020_account_email`. It drops the identity
links, and gives every account without a password an unusable one so the
column can be NOT NULL again.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0021_account_identity"
down_revision: Union[str, None] = "0020_account_email"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS kratos_identity_id UUID")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS accounts_kratos_identity_id_key "
        "ON accounts (kratos_identity_id) WHERE kratos_identity_id IS NOT NULL"
    )
    op.execute(
        "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS setup_code_issued_at TIMESTAMPTZ"
    )
    op.execute(
        "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS setup_code_expires_at TIMESTAMPTZ"
    )
    op.execute("ALTER TABLE accounts ALTER COLUMN password DROP NOT NULL")


def downgrade() -> None:
    # Only rows created after this revision have no password, and their
    # usernames are derived, so this UPDATE passes 0017's NOT VALID check.
    # '!' isn't a bcrypt hash, so no password matches it.
    op.execute("UPDATE accounts SET password = '!' WHERE password IS NULL")
    op.execute("ALTER TABLE accounts ALTER COLUMN password SET NOT NULL")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS setup_code_expires_at")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS setup_code_issued_at")
    op.execute("DROP INDEX IF EXISTS accounts_kratos_identity_id_key")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS kratos_identity_id")
