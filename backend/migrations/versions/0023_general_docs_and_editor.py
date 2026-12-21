"""A "general" (non-financial) report type, and an Editor role.

- reports.report_type may be 'general': a document that isn't a financial report (a brochure,
  a course book). Its currency and reporting unit are optional (stored as 'XXX', the ISO code
  for "no currency", and ''), and the money checks (units, periods, currency signs) skip it.
- memberships.role and invites.role may be 'client_editor': uploads, edits, approves and
  publishes reports, but doesn't manage the team, domain, analytics, billing or audit log.

Revision ID: 0023
"""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

_TYPES_OLD = "('quarterly_results', 'investor_presentation', 'annual_report', 'other')"
_TYPES_NEW = "('quarterly_results', 'investor_presentation', 'annual_report', 'other', 'general')"
_ROLES_OLD = "('client_admin', 'client_reviewer')"
_ROLES_NEW = "('client_admin', 'client_editor', 'client_reviewer')"


def _swap_check(table: str, column: str, values: str) -> None:
    # The CHECKs were created inline (0001/0002), so Postgres named them <table>_<column>_check.
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_{column}_check")
    op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {table}_{column}_check CHECK ({column} IN {values})")


def upgrade() -> None:
    _swap_check("reports", "report_type", _TYPES_NEW)
    _swap_check("memberships", "role", _ROLES_NEW)
    _swap_check("invites", "role", _ROLES_NEW)


def downgrade() -> None:
    op.execute("UPDATE reports SET report_type = 'other' WHERE report_type = 'general'")
    op.execute("UPDATE memberships SET role = 'client_reviewer' WHERE role = 'client_editor'")
    op.execute("UPDATE invites SET role = 'client_reviewer' WHERE role = 'client_editor'")
    _swap_check("reports", "report_type", _TYPES_OLD)
    _swap_check("memberships", "role", _ROLES_OLD)
    _swap_check("invites", "role", _ROLES_OLD)
