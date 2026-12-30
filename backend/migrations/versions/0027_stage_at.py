"""When a build's step last moved: report_versions.stage_at.

Set by app.pipeline._set_stage each time the stage text changes ("reading page 3 of 37" ->
"reading page 4 of 37"), so the progress screen can say which step is running, and when one has
stopped moving for a while (app.progress). NULL for versions built before this migration.

Revision ID: 0027
"""

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE report_versions ADD COLUMN stage_at timestamptz")


def downgrade() -> None:
    op.execute("ALTER TABLE report_versions DROP COLUMN IF EXISTS stage_at")
