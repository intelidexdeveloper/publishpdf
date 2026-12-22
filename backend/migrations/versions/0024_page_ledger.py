"""PDF pages, counted on their own: page_ledger.

A plan's monthly pages used to be its AI credits shown as pages, so one PDF "used" a different
number each time. Now each PDF uploaded counts the pages it really has (app.page_meter), and AI
credits stay a second allowance.

page_ledger, one row per change:
- usage: a PDF uploaded. pages: the pages it has; added: minus the part of them taken from pages
  the workspace bought (0 when the month's pages covered it). A PDF whose build failed stops
  counting while its version is 'failed', so nothing has to be handed back.
- purchase / refund: a pack bought or refunded. added: the pages it added or took back.
- opening: the pages in the credits a workspace had already bought when this was applied, at the
  rate they were sold (app.plans.pages_for). Nobody loses pages they paid for.

PDFs uploaded before this migration are not counted: a rule that didn't exist when they were
uploaded doesn't use up anyone's month.

A workspace writes only its own usage rows; packs are written by the payment code (system context).

Revision ID: 0024
"""

from alembic import op

from app.rls_sql import ADMIN, SYSTEM, TENANT, app_role

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SELECT set_config('app.system', 'on', true)")
    op.execute("""
        CREATE TABLE page_ledger (
            id          bigserial PRIMARY KEY,
            tenant_id   uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            kind        text NOT NULL CHECK (kind IN ('opening', 'purchase', 'refund', 'usage')),
            pages       integer NOT NULL DEFAULT 0 CHECK (pages >= 0),
            added       integer NOT NULL DEFAULT 0,
            version_id  uuid REFERENCES report_versions(id) ON DELETE SET NULL,
            payment_id  bigint REFERENCES payments(id) ON DELETE SET NULL,
            created_at  timestamptz NOT NULL DEFAULT now(),
            CHECK (CASE WHEN kind = 'usage' THEN added <= 0 AND -added <= pages
                        WHEN kind = 'refund' THEN added <= 0 AND pages = 0
                        ELSE added >= 0 AND pages = 0 END)
        );
        CREATE UNIQUE INDEX page_ledger_version_once ON page_ledger(version_id) WHERE version_id IS NOT NULL;
        CREATE UNIQUE INDEX page_ledger_payment_once ON page_ledger(payment_id, kind) WHERE payment_id IS NOT NULL;
        CREATE INDEX page_ledger_tenant_at_idx ON page_ledger(tenant_id, created_at DESC);
        ALTER TABLE page_ledger ENABLE ROW LEVEL SECURITY;
        ALTER TABLE page_ledger FORCE ROW LEVEL SECURITY;
    """)
    op.execute(f"""
        CREATE POLICY page_ledger_read ON page_ledger FOR SELECT USING ({TENANT} OR {ADMIN} OR {SYSTEM});
        CREATE POLICY page_ledger_add ON page_ledger FOR INSERT
            WITH CHECK ({SYSTEM} OR ({TENANT} AND kind = 'usage'));
    """)
    # app.plans.pages_for, in SQL: credits / (10/9), to the nearest 5 from 100 up, else whole (at least 1)
    op.execute("""
        INSERT INTO page_ledger (tenant_id, kind, added)
        SELECT id, 'opening', CASE WHEN credit_balance * 0.9 >= 100 THEN (round(credit_balance * 0.9 / 5) * 5)::int
                                   ELSE greatest(1, round(credit_balance * 0.9))::int END
        FROM tenants WHERE credit_balance > 0
    """)
    app = app_role()
    op.execute(f"GRANT SELECT, INSERT ON page_ledger TO {app}")            # append-only
    op.execute(f"GRANT USAGE ON SEQUENCE page_ledger_id_seq TO {app}")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS page_ledger")
