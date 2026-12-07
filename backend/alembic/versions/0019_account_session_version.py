"""accounts gain a session_version, so sessions can be revoked

Revision ID: 0019_account_session_version
Revises: 0018_profile_betel_areca
Create Date: 2026-12-07

Issue #211. A session is a self-contained JWT, so until now nothing could end
one before it expired: disabling an account or resetting its password left
every signed-in browser signed in for up to JWT_EXPIRE_MIN.

The session JWT now carries this column as its `sv` claim, and every request
compares the two. Bumping the column ends every session minted before the bump.

Existing rows start at 0. That's safe because tokens minted before this
release carry no `sv` at all, which the new check treats as invalid: the
deploy signs everyone out once. New rows get a random starting value from the
model instead (see models.Account), so a username that is deleted and created
again can't match a token minted for the old account.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0019_account_session_version"
down_revision: Union[str, None] = "0018_profile_betel_areca"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS "
        "session_version INTEGER NOT NULL DEFAULT 0"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS session_version")
