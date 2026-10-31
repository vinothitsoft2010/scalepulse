"""Create the telemetry aggregate read model and projector checkpoint."""

from alembic import op

revision = "0001_analytics_read_model"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS query")
    op.execute(
        "CREATE TABLE query.projector_checkpoint ("
        "singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton), "
        "last_global_position bigint NOT NULL CHECK (last_global_position >= 0), "
        "updated_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute(
        "INSERT INTO query.projector_checkpoint (singleton, last_global_position) VALUES (true, 0)"
    )
    op.execute(
        "CREATE TABLE query.request_stats_minute ("
        "minute timestamptz NOT NULL, "
        "tenant_id uuid NOT NULL, "
        "route_template text NOT NULL, "
        "request_count bigint NOT NULL DEFAULT 0, "
        "error_count bigint NOT NULL DEFAULT 0, "
        "latency_sum_microseconds numeric(30, 0) NOT NULL DEFAULT 0, "
        "max_latency_microseconds bigint NOT NULL DEFAULT 0, "
        "PRIMARY KEY (minute, tenant_id, route_template))"
    )
    op.execute(
        "CREATE INDEX request_stats_tenant_minute_idx "
        "ON query.request_stats_minute (tenant_id, minute DESC)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE query.request_stats_minute")
    op.execute("DROP TABLE query.projector_checkpoint")
