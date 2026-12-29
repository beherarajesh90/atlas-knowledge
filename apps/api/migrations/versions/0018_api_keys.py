"""API keys for the MCP endpoint, and the switch for asking a second model.

Design notes
- Only the SHA-256 of a key is stored. A key is 256 random bits, so a fast hash is enough: there
  is nothing to guess.
- Row-level security hides a key until the workspace is known, and a request with a key doesn't
  know it yet. One narrow function looks the hash up and returns ids only; every other check is
  made afterwards under that identity.
- mcp_calls holds one row per tool call for the hourly limit. It has no text.

Revision ID: 0018
Revises: 0017
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE tenant_settings
  ADD COLUMN allow_api_keys boolean NOT NULL DEFAULT false,
  ADD COLUMN retry_refusals boolean NOT NULL DEFAULT false;

CREATE TABLE api_keys (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 100),
  key_hash text NOT NULL UNIQUE CHECK (char_length(key_hash) = 64),
  ending text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  last_used_on date,
  CHECK (expires_at <= created_at + interval '90 days')
);
CREATE INDEX ON api_keys (tenant_id, user_id, created_at DESC);

CREATE TABLE mcp_calls (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON mcp_calls (tenant_id, user_id, at);

ALTER TABLE api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE mcp_calls ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON api_keys
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON mcp_calls
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

CREATE FUNCTION atlas_find_api_key(p_hash text)
RETURNS TABLE (key_id uuid, user_id uuid, tenant_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT k.id, k.user_id, k.tenant_id FROM api_keys k WHERE k.key_hash = p_hash
$$;
REVOKE EXECUTE ON FUNCTION atlas_find_api_key(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_find_api_key(text) TO atlas_app;
"""

DOWN = """
DROP FUNCTION atlas_find_api_key(text);
DROP TABLE mcp_calls, api_keys;
ALTER TABLE tenant_settings DROP COLUMN allow_api_keys, DROP COLUMN retry_refusals;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
