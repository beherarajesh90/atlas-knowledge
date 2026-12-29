"""Sources that are synced into a workspace.

Design notes
- Which folder feeds which workspace is the operator's configuration, never the database, so no
  request can point Atlas at a path. These tables hold what was found.
- A person is matched by an e-mail address the identity provider has verified. It is kept apart
  from the address in the profile, which changes without being checked.

Revision ID: 0022
Revises: 0021
"""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE users ADD COLUMN verified_email text, ADD COLUMN verified_email_at timestamptz;

CREATE TABLE connector_sources (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
  kind text NOT NULL,
  status text NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'ok', 'paused', 'error', 'off')),
  message text,
  pending_removals integer NOT NULL DEFAULT 0,
  pending_digest text,  -- names the items an admin is asked about
  confirmed_digest text,
  run_requested boolean NOT NULL DEFAULT false,
  last_run_at timestamptz,
  UNIQUE (tenant_id, name),
  UNIQUE (tenant_id, id)
);

CREATE TABLE connector_items (
  tenant_id uuid NOT NULL,
  source_id uuid NOT NULL,
  external_id text NOT NULL,
  document_id uuid,
  marker text NOT NULL,
  problem text,
  retry boolean NOT NULL DEFAULT false,
  PRIMARY KEY (source_id, external_id),
  FOREIGN KEY (tenant_id, source_id) REFERENCES connector_sources (tenant_id, id)
    ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id)
    ON DELETE SET NULL (document_id)
);
CREATE INDEX ON connector_items (tenant_id, document_id);

ALTER TABLE connector_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE connector_items ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON connector_sources
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON connector_items
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

-- The maintenance service has to find sources that are no longer configured, in any workspace.
CREATE FUNCTION atlas_connector_sources()
RETURNS TABLE (tenant_id uuid, source_id uuid, name text, admin_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT s.tenant_id, s.id, s.name,
    (SELECT m.user_id FROM tenant_memberships m WHERE m.tenant_id = s.tenant_id
       AND m.role = 'admin' AND m.status = 'active' ORDER BY m.created_at LIMIT 1)
  FROM connector_sources s WHERE s.status <> 'off'
$$;
REVOKE EXECUTE ON FUNCTION atlas_connector_sources() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_connector_sources() TO atlas_app;
"""

# Synced documents would become their owner's to read without the rule that goes with this
# version, so they are marked deleted.
DOWN = """
UPDATE documents SET status = 'deleted', deleted_at = now()
  WHERE source_type = 'connector' AND status <> 'deleted';
DROP FUNCTION atlas_connector_sources();
DROP TABLE connector_items, connector_sources;
ALTER TABLE users DROP COLUMN verified_email, DROP COLUMN verified_email_at;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
