"""A way to list every document that belongs in the search index.

The search index is derived data: the text of every passage is in Postgres (chunks), the sharing
rules are in Postgres (document_acl), and only the vectors live nowhere else. Rebuilding the index
means walking every document in every workspace, which the runtime role cannot do through
row-level security, so this one narrow function does the listing. It returns ids only.

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

UP = """
CREATE FUNCTION atlas_index_work(p_after uuid, p_limit int)
RETURNS TABLE (tenant_id uuid, document_id uuid, version_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT d.tenant_id, d.id, d.current_version_id
  FROM documents d
  WHERE d.status <> 'deleted' AND d.current_version_id IS NOT NULL
    AND (p_after IS NULL OR d.id > p_after)
  ORDER BY d.id LIMIT p_limit
$$;
REVOKE EXECUTE ON FUNCTION atlas_index_work(uuid, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_index_work(uuid, int) TO atlas_app;
"""

DOWN = "DROP FUNCTION atlas_index_work(uuid, int);"


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
