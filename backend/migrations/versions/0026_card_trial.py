"""A card at signup: the free trial runs on a Razorpay subscription that first charges when it ends.

subscriptions: one row per Razorpay subscription a workspace opened to start its trial (app.card_trial).
The plan and monthly amount are copied from the server's plan table when it is made. Status follows
Razorpay's: created (Checkout not finished) -> authenticated (card or UPI mandate saved, nothing
charged yet) -> active (charged at least once) -> pending / halted (a charge failed) -> cancelled or
completed. charge_at: when Razorpay first charges it (the trial's end).

razorpay_plans: the Razorpay plan (Plans API) made for each of PublishPDF's plans at each price, so
one is made once and reused.

payments.razorpay_subscription_id: a month of a plan Razorpay charged on a subscription (its
order is the invoice's order).

Revision ID: 0026
"""

from alembic import op

from app.rls_sql import ADMIN, SYSTEM, TENANT, app_role

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    app = app_role()
    op.execute("""
        CREATE TABLE razorpay_plans (
            plan            text NOT NULL,
            amount_paise    integer NOT NULL CHECK (amount_paise > 0),
            key_mode        text NOT NULL CHECK (key_mode IN ('test', 'live')),
            razorpay_plan_id text NOT NULL UNIQUE,
            created_at      timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (plan, amount_paise, key_mode)
        );
        ALTER TABLE razorpay_plans ENABLE ROW LEVEL SECURITY;
        ALTER TABLE razorpay_plans FORCE ROW LEVEL SECURITY;

        CREATE TABLE subscriptions (
            id                       bigserial PRIMARY KEY,
            tenant_id                uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            plan                     text NOT NULL,
            amount_paise             integer NOT NULL CHECK (amount_paise > 0),
            razorpay_subscription_id text NOT NULL UNIQUE,
            status                   text NOT NULL DEFAULT 'created'
                CHECK (status IN ('created', 'authenticated', 'active', 'pending', 'halted', 'cancelled', 'completed')),
            charge_at                timestamptz NOT NULL,
            authenticated_at         timestamptz,
            cancelled_at             timestamptz,
            last_charged_at          timestamptz,
            error_description        text,
            created_by               uuid,
            created_at               timestamptz NOT NULL DEFAULT now(),
            updated_at               timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX subscriptions_tenant_idx ON subscriptions(tenant_id, created_at DESC);
        ALTER TABLE subscriptions ENABLE ROW LEVEL SECURITY;
        ALTER TABLE subscriptions FORCE ROW LEVEL SECURITY;

        ALTER TABLE payments ADD COLUMN razorpay_subscription_id text;
    """)
    op.execute(f"""
        CREATE POLICY razorpay_plans_all ON razorpay_plans FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM});
        CREATE POLICY subscriptions_read ON subscriptions FOR SELECT USING ({TENANT} OR {ADMIN} OR {SYSTEM});
        CREATE POLICY subscriptions_write ON subscriptions FOR ALL USING ({SYSTEM}) WITH CHECK ({SYSTEM});
    """)
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON razorpay_plans TO {app}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON subscriptions TO {app}")
    op.execute(f"GRANT USAGE ON SEQUENCE subscriptions_id_seq TO {app}")


def downgrade() -> None:
    op.execute("ALTER TABLE payments DROP COLUMN IF EXISTS razorpay_subscription_id")
    op.execute("DROP TABLE IF EXISTS subscriptions")
    op.execute("DROP TABLE IF EXISTS razorpay_plans")
