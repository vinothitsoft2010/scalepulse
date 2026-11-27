"""Add the transactional Kafka outbox."""

from alembic import op

revision = "0003_kafka_outbox"
down_revision = "0002_append_only_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE ingest.kafka_outbox ("
        "global_position bigint PRIMARY KEY REFERENCES ingest.events(global_position), "
        "tenant_id uuid NOT NULL, "
        "payload bytea NOT NULL, "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "published_at timestamptz, "
        "attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0))"
    )
    op.execute(
        "CREATE INDEX kafka_outbox_pending_idx ON ingest.kafka_outbox (global_position) "
        "WHERE published_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE ingest.kafka_outbox")
