"""accounts gain a session_version, so sessions can be revoked

Revision ID: 0019_account_session_version
Revises: 0018_profile_betel_areca
Create Date: 2026-12-07

Issue #211. A session is a self-contained JWT, so until now nothing could end
one before it expired: disabling an account or resetting its password left
every signed-in browser signed in for up to JWT_EXPIRE_MIN.

The session JWT now carries this column as its `sv` claim, and every request
compares the two. Bumping the column ends every session minted before the bump.

Every row gets a random starting value, existing rows included, so a
username that is deleted and created again can't match a token minted for the
old account. Tokens minted before this release
carry no `sv` at all, which the new check treats as invalid: the deploy signs
everyone out once. The random values also matter on a downgrade followed by a
re-upgrade: a fixed starting value would bring back every token minted before
a reset that the downgrade forgot, until it expired.

The random value is the column default, so Postgres evaluates it once per row
while it rewrites the (small) table. Not an UPDATE afterwards: an UPDATE
re-checks the NOT VALID constraint 0017 may have left on grandfathered
usernames, fails, and the API wouldn't start.

Rolling back: run `alembic downgrade 0018_profile_betel_areca` from this
release's image first. The older image's entrypoint runs `alembic upgrade
head`, doesn't know this revision, and exits, so the API wouldn't start.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0019_account_session_version"
down_revision: Union[str, None] = "0018_profile_betel_areca"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Same range as models._initial_session_version. Spelled out rather than
# imported: a migration must not change when the model does.
SESSION_VERSION_DEFAULT = "(floor(random() * 1073741824)::int)"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS "
        f"session_version INTEGER NOT NULL DEFAULT {SESSION_VERSION_DEFAULT}"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS session_version")
