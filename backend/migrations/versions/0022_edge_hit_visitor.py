"""Unique visitors on a workspace's Analytics page (app.public.visitor_id).

Each logged visit to a published site gets a visitor code: a keyed hash of the visitor's IP
address and browser, the workspace and the day. The same person on the same day has the same
code, so they are counted once; the code changes every day and the IP address is never stored.
Visits logged before this migration have none and are left out of visitor counts.

Revision ID: 0022
"""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE edge_hits ADD COLUMN IF NOT EXISTS visitor text")


def downgrade() -> None:
    op.execute("ALTER TABLE edge_hits DROP COLUMN IF EXISTS visitor")
