"""accounts gain a login email

Revision ID: 0020_account_email
Revises: 0019_account_session_version
Create Date: 2026-12-09

Issue #219, the first step of the switch to Ory (#218). Every account gets a
login email (plan §3.2): `accounts.email`, lowercased, unique among the rows
that have one. It stays nullable because a rejected doctor's account row is a
tombstone that frees its address for a reapply; the app requires an email for
every live account.

`doctor.email` widens to 320 so one rule (NewEmail) fits both columns. It
stays the doctor's profile and audit copy, written together with
`accounts.email` while the doctor is live (D22).

Schema only. Existing rows keep a NULL email: the switch is a hard cutover
onto an empty system (plan §7), and a backfill UPDATE would re-check the
NOT VALID username constraint from 0017 on grandfathered rows and fail. The
app's email checks also look at `doctor.email`, so a doctor created before
this revision still holds their address.

Rolling back: `alembic downgrade 0019_account_session_version`. It drops the
column and its emails, and fails if a doctor's email no longer fits in 255.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0020_account_email"
down_revision: Union[str, None] = "0019_account_session_version"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS email VARCHAR(320)")
    # Kratos stores and compares the login email lowercased; so does the app.
    op.execute(
        "ALTER TABLE accounts ADD CONSTRAINT accounts_email_lowercase "
        "CHECK (email = lower(email))"
    )
    op.execute(
        "CREATE UNIQUE INDEX accounts_email_key ON accounts (email) "
        "WHERE email IS NOT NULL"
    )
    op.execute("ALTER TABLE doctor ALTER COLUMN email TYPE VARCHAR(320)")


def downgrade() -> None:
    op.execute("ALTER TABLE doctor ALTER COLUMN email TYPE VARCHAR(255)")
    op.execute("DROP INDEX IF EXISTS accounts_email_key")
    op.execute("ALTER TABLE accounts DROP CONSTRAINT IF EXISTS accounts_email_lowercase")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS email")
