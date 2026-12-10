"""The institution links the app has accepted for each account

Revision ID: 0026_account_sso_links
Revises: 0025_institutions
Create Date: 2026-12-11

Issue #262 (SSO-1c, plan §9.3).

- `accounts.sso_links`: the Kratos `oidc` identifiers (`<provider
  id>:<subject>`) the app has accepted as this account's institution
  sign-in. Kratos lets anyone with a privileged session link an institution
  account; the app accepts the first one it sees an account sign in with,
  and an institution that requires its own sign-in lets the account in only
  through accepted links. Empty until then.

Schema only: no account has accepted a link yet.

Rolling back: `alembic downgrade 0025_institutions` drops the column, and
every account's accepted links with it. Each is accepted again at its next
sign-in through its institution, as long as it holds one link.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0026_account_sso_links"
down_revision: Union[str, None] = "0025_institutions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS sso_links TEXT[] NOT NULL DEFAULT '{}'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS sso_links")
