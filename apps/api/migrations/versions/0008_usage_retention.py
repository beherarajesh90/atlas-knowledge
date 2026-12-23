"""A way to delete old usage rows, and nothing else.

Usage rows hold no text, but they do tie a person to a time, a model and a cost, so they should not
be kept forever. The app role cannot delete them (that is deliberate: nobody can erase their own
usage to dodge a limit). Retention is done by this one function, which takes a cutoff and removes
only usage rows older than it, across all workspaces. The maintenance service calls it.

Revision ID: 0008
Revises: 0007
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

UP = """
CREATE INDEX usage_events_created_at_idx ON usage_events (created_at);
CREATE FUNCTION atlas_prune_usage(p_before timestamptz) RETURNS bigint
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH gone AS (DELETE FROM usage_events WHERE created_at < p_before RETURNING 1)
  SELECT count(*) FROM gone
$$;
REVOKE EXECUTE ON FUNCTION atlas_prune_usage(timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_prune_usage(timestamptz) TO atlas_app;
"""

DOWN = """
DROP FUNCTION atlas_prune_usage(timestamptz);
DROP INDEX usage_events_created_at_idx;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
