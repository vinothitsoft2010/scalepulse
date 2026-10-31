"""Index tenant and policy list queries."""

from alembic import op

revision = "0002_admin_composite_indexes"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX tenants_created_tenant_idx ON tenants (created_at DESC, tenant_id ASC)"
    )
    op.execute(
        "CREATE INDEX policies_tenant_created_policy_idx "
        "ON rate_limit_policies (tenant_id ASC, created_at DESC, policy_id ASC)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX policies_tenant_created_policy_idx")
    op.execute("DROP INDEX tenants_created_tenant_idx")
