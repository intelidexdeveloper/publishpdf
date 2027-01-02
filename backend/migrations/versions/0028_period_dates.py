"""The reporting period's first and last day, as given with an upload: reports.period_start and
period_end. They were asked for and checked, then dropped. NULL: not given.

Revision ID: 0028
"""

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE reports ADD COLUMN period_start date, ADD COLUMN period_end date")


def downgrade() -> None:
    op.execute("ALTER TABLE reports DROP COLUMN IF EXISTS period_start, DROP COLUMN IF EXISTS period_end")
