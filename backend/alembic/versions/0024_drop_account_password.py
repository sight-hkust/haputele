"""Drop the local login's password hash

Revision ID: 0024_drop_account_password
Revises: 0023_setup_completed
Create Date: 2026-12-09

Issue #224 (plan §5.2(c), D28).

The local login is gone: everyone signs in through Hydra and Kratos, which
hold the passwords, and the app never sees one. `accounts.password`, the
local login's bcrypt hash, goes with it.

An account created before #220 has a hash and no Kratos identity, so this
takes away its only way to sign in: the hard cutover (plan §7). The
upgrade logs each one. A reset gives it an identity and a setup code: an
admin's or the sys-admin's "Reset password" for an operating account or a
doctor, and for the sys-admin themself the emergency command
(`python -m app.scripts.sysadmin_setup_code`).

Rolling back: `alembic downgrade 0023_setup_completed` adds the column back
holding `'!'`, which no password matches, so the local login of 0021–0023
refuses every account. The hashes are gone for good. It's a default, not an
UPDATE: an UPDATE would re-check 0017's username constraint, which may be
NOT VALID with rows it grandfathered. For the same reason 0021's own
downgrade, which fills NULLs, then finds none.
"""
import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0024_drop_account_password"
down_revision: Union[str, None] = "0023_setup_completed"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Reaches the operator through `docker compose logs api`, as 0017's does.
_log = logging.getLogger("alembic.runtime.migration")
_LISTED = 20


def upgrade() -> None:
    conn = op.get_bind()
    has_column = conn.execute(sa.text(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'accounts' AND column_name = 'password'"
    )).scalar()
    if has_column:
        stranded = conn.execute(sa.text(
            "SELECT username, role FROM accounts "
            "WHERE kratos_identity_id IS NULL AND password IS NOT NULL AND password <> '!' "
            "ORDER BY username"
        )).all()
        if stranded:
            _report(stranded)
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS password")


def _report(stranded) -> None:
    shown = stranded[:_LISTED]
    listing = "\n".join(f"      {username!r} ({role})" for username, role in shown)
    if len(stranded) > len(shown):
        listing += f"\n      ... and {len(stranded) - len(shown)} more"
    _log.warning(
        "\n"
        "  ============ ACCOUNTS THAT NEED A PASSWORD RESET ============\n"
        f"  {len(stranded)} account(s) from before Kratos signed in with a local\n"
        "  password, which this migration removes, and have no Kratos identity:\n"
        f"{listing}\n"
        "\n"
        "  They can't sign in until they're reset: \"Reset password\" on the\n"
        "  account or doctor page gives them an identity and a setup code\n"
        "  (an account with no login email needs one first). For the\n"
        "  sys-admin, run\n"
        "    docker compose exec api python -m app.scripts.sysadmin_setup_code --email <address>\n"
        "  ==============================================================\n"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS password VARCHAR(255) DEFAULT '!'")
    op.execute("ALTER TABLE accounts ALTER COLUMN password DROP DEFAULT")
