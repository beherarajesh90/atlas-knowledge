"""Totals for /metrics.

Revision ID: 0023
Revises: 0022

Row-level security would show the app role nothing without a workspace, so one function counts
across all of them. It returns numbers and fixed words only.
"""

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

UP = """
CREATE FUNCTION atlas_metrics()
RETURNS TABLE (metric text, status text, value double precision)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT 'workspaces', '', count(*)::float8 FROM tenants
  UNION ALL SELECT 'documents', d.status, count(*) FROM documents d GROUP BY d.status
  UNION ALL SELECT 'ingestion_jobs', j.status, count(*) FROM ingestion_jobs j GROUP BY j.status
  UNION ALL SELECT 'ingestion_oldest_queued_seconds', '',
    coalesce(extract(epoch FROM now() - min(j.updated_at)), 0)
    FROM ingestion_jobs j WHERE j.status = 'queued'
  UNION ALL SELECT 'index_outbox_pending', '', count(*)
    FROM index_outbox o WHERE o.processed_at IS NULL
  UNION ALL SELECT 'index_outbox_oldest_seconds', '',
    coalesce(extract(epoch FROM now() - min(o.created_at)), 0)
    FROM index_outbox o WHERE o.processed_at IS NULL
  UNION ALL SELECT 'connector_sources', c.status, count(*) FROM connector_sources c
    GROUP BY c.status
  UNION ALL SELECT 'purge_pending', '', count(*) FROM documents d
    WHERE d.purge_requested_at IS NOT NULL AND d.purged_at IS NULL AND d.held_at IS NULL
  UNION ALL SELECT 'answers_last_hour', u.status, count(*) FROM usage_events u
    WHERE u.created_at > now() - interval '1 hour' GROUP BY u.status
$$;
REVOKE EXECUTE ON FUNCTION atlas_metrics() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_metrics() TO atlas_app;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute("DROP FUNCTION atlas_metrics()")
