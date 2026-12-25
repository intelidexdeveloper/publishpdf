"""domains.failing_since: when a live domain's DNS checks started failing.

One bad DNS answer used to take a live site down and email its admins. A live domain now fails only
once its checks have kept failing for a while (app.domains.CONFIRM_FAILURE), so the start is kept.
Null: the last conclusive check was fine, or the domain isn't live.

Revision ID: 0025
"""

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE domains ADD COLUMN failing_since timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE domains DROP COLUMN IF EXISTS failing_since")
