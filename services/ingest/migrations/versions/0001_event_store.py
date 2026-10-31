"""Create the append-only telemetry event store."""

from alembic import op

revision = "0001_event_store"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS ingest")
    op.execute(
        "CREATE TABLE ingest.feed_position ("
        "singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton), "
        "last_position bigint NOT NULL CHECK (last_position >= 0))"
    )
    op.execute("INSERT INTO ingest.feed_position (singleton, last_position) VALUES (true, 0)")
    op.execute(
        "CREATE TABLE ingest.stream_versions ("
        "stream_id uuid PRIMARY KEY, last_version bigint NOT NULL CHECK (last_version > 0))"
    )
    op.execute(
        "CREATE TABLE ingest.events ("
        "global_position bigint PRIMARY KEY, "
        "stream_id uuid NOT NULL, "
        "stream_version bigint NOT NULL CHECK (stream_version > 0), "
        "event_id uuid NOT NULL UNIQUE, "
        "event_type text NOT NULL, "
        "schema_version smallint NOT NULL CHECK (schema_version > 0), "
        "occurred_at timestamptz NOT NULL, "
        "recorded_at timestamptz NOT NULL DEFAULT now(), "
        "payload bytea NOT NULL, "
        "UNIQUE (stream_id, stream_version))"
    )
    op.execute(
        "CREATE INDEX events_recorded_position_idx ON ingest.events (recorded_at, global_position)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE ingest.events")
    op.execute("DROP TABLE ingest.stream_versions")
    op.execute("DROP TABLE ingest.feed_position")
