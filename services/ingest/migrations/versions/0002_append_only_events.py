"""Prevent updates and deletes to the event store."""

from alembic import op

revision = "0002_append_only_events"
down_revision = "0001_event_store"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE FUNCTION ingest.reject_event_mutation() RETURNS trigger "
        "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'ingest.events is append-only'; END $$"
    )
    op.execute(
        "CREATE TRIGGER events_append_only BEFORE UPDATE OR DELETE ON ingest.events "
        "FOR EACH ROW EXECUTE FUNCTION ingest.reject_event_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER events_append_only ON ingest.events")
    op.execute("DROP FUNCTION ingest.reject_event_mutation()")
