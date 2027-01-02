"""A domain belongs to whoever proves it: several workspaces may have entered the same hostname, and
only one may have it verified (before, entering it was enough to keep everyone else out).

Revision ID: 0030
"""

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE domains DROP CONSTRAINT IF EXISTS domains_hostname_key;
        CREATE UNIQUE INDEX domains_one_owner ON domains(hostname) WHERE status IN ('verified', 'ssl_issuing', 'live');
        CREATE INDEX domains_hostname_idx ON domains(hostname);
    """)


def downgrade() -> None:
    # (keeps the verified claim of a hostname, or else the oldest still wanted; the others are marked removed)
    op.execute("SELECT set_config('app.system', 'on', true)")
    op.execute("""
        UPDATE domains d SET status = 'removed', hostname = d.hostname || '.removed-' || left(d.id::text, 8)
        WHERE EXISTS (
            SELECT 1 FROM domains o WHERE o.hostname = d.hostname AND o.id <> d.id
              AND (d.status NOT IN ('verified', 'ssl_issuing', 'live'), d.status = 'removed', d.created_at, d.id)
                > (o.status NOT IN ('verified', 'ssl_issuing', 'live'), o.status = 'removed', o.created_at, o.id));
        DROP INDEX IF EXISTS domains_one_owner;
        DROP INDEX IF EXISTS domains_hostname_idx;
        ALTER TABLE domains ADD CONSTRAINT domains_hostname_key UNIQUE (hostname);
    """)
