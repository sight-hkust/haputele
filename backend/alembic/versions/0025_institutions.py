"""The institutions registry

Revision ID: 0025_institutions
Revises: 0024_drop_account_password
Create Date: 2026-12-10

Issue #261 (SSO-1b, plan §9.4).

- `institutions`: an organisation whose staff may sign in through its own
  OIDC provider. `name` is unique ignoring case; `slug` is unique and
  url-safe. `email_domains` are the lowercased domains whose new accounts
  default to it; `kratos_provider_ids` the Kratos OIDC providers that are
  its own (D20: one provider belongs to one institution). `sso_required`
  refuses password sign-in for its accounts (#262 enforces it), and needs a
  provider to sign in with.
- `accounts.institution_id`: the account's institution, if any. RESTRICT:
  an institution with accounts can't be deleted.

A domain or a provider belonging to one institution at most can't be a
plain unique index over arrays; services/institutions.py enforces both
under a lock. The constraints here are the ones a row can check alone.

Schema only: no account has an institution yet.

Rolling back: `alembic downgrade 0024_drop_account_password` drops the
column and the table, and every account's institution with them.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0025_institutions"
down_revision: Union[str, None] = "0024_drop_account_password"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS institutions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name TEXT NOT NULL,
            slug TEXT NOT NULL,
            email_domains TEXT[] NOT NULL DEFAULT '{}',
            kratos_provider_ids TEXT[] NOT NULL DEFAULT '{}',
            sso_required BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT institutions_slug_key UNIQUE (slug),
            CONSTRAINT institutions_name_not_blank CHECK (btrim(name) <> ''),
            CONSTRAINT institutions_slug_format
                CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
            CONSTRAINT institutions_email_domains_lowercase
                CHECK (email_domains::text = lower(email_domains::text)),
            CONSTRAINT institutions_sso_needs_a_provider
                CHECK (NOT sso_required OR cardinality(kratos_provider_ids) > 0)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS institutions_name_key ON institutions (lower(name))"
    )
    op.execute(
        "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS institution_id UUID "
        "CONSTRAINT accounts_institution_id_fkey REFERENCES institutions (id) ON DELETE RESTRICT"
    )
    # The delete check and each institution's account count look accounts
    # up by it.
    op.execute(
        "CREATE INDEX IF NOT EXISTS accounts_institution_id_idx ON accounts (institution_id) "
        "WHERE institution_id IS NOT NULL"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS accounts_institution_id_idx")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS institution_id")
    op.execute("DROP TABLE IF EXISTS institutions")
