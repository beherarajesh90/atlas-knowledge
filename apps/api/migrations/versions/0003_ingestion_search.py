"""Document versions, ingestion jobs, chunks and the index outbox.

Design notes
- A document has many versions; only documents.current_version_id is searchable. A version is
  promoted when its job succeeds, so a failed upload never replaces working content.
- One ingestion job per version. Workers claim a job with a conditional UPDATE, so a duplicate or
  late delivery does nothing. Chunks are unique on (version_id, ordinal), so a retry after a crash
  rewrites the same rows instead of adding more.
- index_outbox records changes the search index must learn about (ACL edits, owner changes,
  deletions). The row is written in the same transaction as the change, so the index converges
  even if the request succeeds and the worker is down.
- Two SECURITY DEFINER functions let background work find rows across tenants without the runtime
  role bypassing row-level security. They return ids only. Everything else the worker does runs
  inside a normal session with app.tenant_id set to that row's tenant.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UP = """
CREATE TABLE document_versions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  document_id uuid NOT NULL,
  version_number int NOT NULL,
  filename text NOT NULL,
  mime_type text NOT NULL,
  size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
  content_hash text NOT NULL,
  storage_key text NOT NULL,
  parser_version text,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'ready', 'failed')),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (document_id, version_number),
  UNIQUE (document_id, content_hash),
  FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id) ON DELETE CASCADE
);
ALTER TABLE documents ADD COLUMN current_version_id uuid;
ALTER TABLE documents ADD FOREIGN KEY (tenant_id, current_version_id)
  REFERENCES document_versions (tenant_id, id);

CREATE TABLE ingestion_jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  document_id uuid NOT NULL,
  version_id uuid NOT NULL UNIQUE,
  status text NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
  attempt_count int NOT NULL DEFAULT 0,
  max_attempts int NOT NULL DEFAULT 5,
  error_code text,
  error_message text,
  locked_until timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  FOREIGN KEY (tenant_id, version_id) REFERENCES document_versions (tenant_id, id)
    ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON ingestion_jobs (tenant_id, created_at DESC);
CREATE INDEX ON ingestion_jobs (status, updated_at);

CREATE TABLE chunks (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  document_id uuid NOT NULL,
  version_id uuid NOT NULL,
  ordinal int NOT NULL,
  text text NOT NULL,
  section text,
  page int,
  content_hash text NOT NULL,
  UNIQUE (version_id, ordinal),
  FOREIGN KEY (tenant_id, version_id) REFERENCES document_versions (tenant_id, id)
    ON DELETE CASCADE
);
CREATE INDEX ON chunks (tenant_id, document_id);

CREATE TABLE index_outbox (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  document_id uuid NOT NULL,
  op text NOT NULL CHECK (op IN ('refresh_acl', 'delete_document')),
  attempts int NOT NULL DEFAULT 0,
  claimed_until timestamptz,
  processed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON index_outbox (created_at) WHERE processed_at IS NULL;

ALTER TABLE document_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE index_outbox ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON document_versions
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON ingestion_jobs
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON chunks
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON index_outbox
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

-- Jobs that were queued but never picked up (the enqueue was lost) or whose worker died while
-- running. Returning a row pushes its updated_at forward, so two sweepers do not both re-send.
CREATE FUNCTION atlas_due_jobs(p_limit int)
RETURNS TABLE (job_id uuid, tenant_id uuid) LANGUAGE sql SECURITY DEFINER
SET search_path = public, pg_temp AS $$
  UPDATE ingestion_jobs j SET updated_at = now()
  WHERE j.id IN (
    SELECT id FROM ingestion_jobs
    WHERE (status = 'queued' AND updated_at < now() - interval '30 seconds')
       OR (status = 'running' AND locked_until < now())
    ORDER BY updated_at LIMIT p_limit FOR UPDATE SKIP LOCKED
  )
  RETURNING j.id, j.tenant_id
$$;

-- Outbox rows nobody holds a lease on. The lease expires, so a crashed relay does not strand rows.
CREATE FUNCTION atlas_claim_outbox(p_limit int)
RETURNS TABLE (outbox_id bigint, tenant_id uuid, document_id uuid, op text)
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE index_outbox o SET claimed_until = now() + interval '2 minutes', attempts = attempts + 1
  WHERE o.id IN (
    SELECT id FROM index_outbox
    WHERE processed_at IS NULL AND (claimed_until IS NULL OR claimed_until < now())
    ORDER BY id LIMIT p_limit FOR UPDATE SKIP LOCKED
  )
  RETURNING o.id, o.tenant_id, o.document_id, o.op
$$;
REVOKE EXECUTE ON FUNCTION atlas_due_jobs(int), atlas_claim_outbox(int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_due_jobs(int), atlas_claim_outbox(int) TO atlas_app;
"""

DOWN = """
DROP FUNCTION atlas_claim_outbox(int);
DROP FUNCTION atlas_due_jobs(int);
ALTER TABLE documents DROP COLUMN current_version_id;
DROP TABLE index_outbox, chunks, ingestion_jobs, document_versions;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
