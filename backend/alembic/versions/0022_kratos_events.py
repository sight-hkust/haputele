"""Kratos events, mail delivery and the auth audit trail

Revision ID: 0022_kratos_events
Revises: 0021_account_identity
Create Date: 2026-12-09

Issue #222 (plan §3.5, §5.2(r), §8.7, D26).

- `accounts.sessions_revoked_at`: every password change up to this moment
  has been accounted for (the last `session_version` bump). The reconcile
  job bumps `session_version` when Kratos's
  `credentials.password.updated_at` is newer, in case the webhook was lost.
  New rows default to their creation time; existing rows stay NULL, which
  counts as never, so the first reconcile ends their sessions once if
  their identity has a password.
- `accounts.own_password_write_at`: that `updated_at` as the app's own last
  write left it. An email change moves it, so only a newer one is a person
  choosing a password.
- `auth_events`: the app's half of the auth audit trail. No foreign key to
  `accounts`, so the trail outlives a deleted account.
- `notification_log.status` and `claimed_at`: what became of a message,
  including why one wasn't sent (a placeholder or suppressed address), and
  when the attempt sending it claimed it. Kratos's recovery mail, delivered
  by the app, is logged here.

Schema only.

Rolling back: `alembic downgrade 0021_account_identity` drops them all; the
audit trail goes with them.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0022_kratos_events"
down_revision: Union[str, None] = "0021_account_identity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Added without a default so existing rows stay NULL; the default then
    # applies to new rows only.
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS sessions_revoked_at TIMESTAMPTZ")
    op.execute(
        "ALTER TABLE accounts ALTER COLUMN sessions_revoked_at SET DEFAULT clock_timestamp()"
    )
    op.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS own_password_write_at TIMESTAMPTZ")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_events (
            id BIGSERIAL PRIMARY KEY,
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            event VARCHAR(64) NOT NULL,
            username VARCHAR(255),
            kratos_identity_id UUID,
            actor VARCHAR(255),
            reason VARCHAR(64),
            detail JSONB NOT NULL DEFAULT '{}'::jsonb,
            ip VARCHAR(64),
            request_id VARCHAR(64)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS auth_events_username_idx "
        "ON auth_events (username, occurred_at DESC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS auth_events_occurred_at_idx ON auth_events (occurred_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS auth_events_event_idx ON auth_events (event, occurred_at DESC)"
    )

    op.execute("ALTER TABLE notification_log ADD COLUMN IF NOT EXISTS status TEXT")
    op.execute("ALTER TABLE notification_log ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE notification_log DROP COLUMN IF EXISTS claimed_at")
    op.execute("ALTER TABLE notification_log DROP COLUMN IF EXISTS status")
    op.execute("DROP TABLE IF EXISTS auth_events")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS own_password_write_at")
    op.execute("ALTER TABLE accounts DROP COLUMN IF EXISTS sessions_revoked_at")
