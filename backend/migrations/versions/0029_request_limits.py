"""request_limits: one row for each request counted against a limit (app.security.limits), by a key
such as "codes-peer:203.0.113.7". Old rows are deleted as the key is used, and hourly.

Revision ID: 0029
"""

from alembic import op

from app.rls_sql import SYSTEM, app_role

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE request_limits (
            key  text NOT NULL,
            at   timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX request_limits_key_at_idx ON request_limits(key, at);
        ALTER TABLE request_limits ENABLE ROW LEVEL SECURITY;
        ALTER TABLE request_limits FORCE ROW LEVEL SECURITY;
    """)
    op.execute(f"CREATE POLICY request_limits_system ON request_limits USING ({SYSTEM}) WITH CHECK ({SYSTEM})")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON request_limits TO {app_role()}")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS request_limits")
