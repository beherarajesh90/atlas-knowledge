"""Identity, tenancy, groups, documents, ACLs, audit log, with row-level security.

Design notes
- Every tenant-owned table carries tenant_id. Children reference parents with composite foreign
  keys (tenant_id, id) so a row can never point at another tenant's parent.
- Row-level security is ENABLED, not FORCED. atlas_owner owns the tables and bypasses RLS, but it
  only runs migrations and the SECURITY DEFINER functions below. atlas_app is not the owner, has
  NOBYPASSRLS, and is always subject to the policies.
- The request context is carried in two transaction-local settings, app.tenant_id and
  app.user_id. When they are unset the policies match nothing.
- audit_events is append-only for atlas_app: UPDATE and DELETE are revoked.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TENANT_TABLES = ["groups", "group_memberships", "documents", "document_acl", "invitations"]

UP = """
CREATE FUNCTION app_tenant() RETURNS uuid LANGUAGE sql STABLE AS
  $$ SELECT nullif(current_setting('app.tenant_id', true), '')::uuid $$;
CREATE FUNCTION app_user() RETURNS uuid LANGUAGE sql STABLE AS
  $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$;
GRANT EXECUTE ON FUNCTION app_tenant(), app_user() TO atlas_app;

CREATE TABLE users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  identity_subject text NOT NULL UNIQUE,
  email text NOT NULL,
  display_name text NOT NULL DEFAULT '',
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tenants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
  plan text NOT NULL DEFAULT 'community',
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tenant_memberships (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role text NOT NULL CHECK (role IN ('admin', 'knowledge_manager', 'employee', 'auditor')),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id)
);
CREATE INDEX ON tenant_memberships (user_id);

CREATE TABLE invitations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  email text NOT NULL,
  role text NOT NULL CHECK (role IN ('admin', 'knowledge_manager', 'employee', 'auditor')),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'revoked')),
  invited_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL DEFAULT now() + interval '14 days'
);
CREATE UNIQUE INDEX invitations_pending_email
  ON invitations (tenant_id, lower(email)) WHERE status = 'pending';

CREATE TABLE groups (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (length(name) BETWEEN 1 AND 80),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, name)
);

CREATE TABLE group_memberships (
  tenant_id uuid NOT NULL,
  group_id uuid NOT NULL,
  user_id uuid NOT NULL,
  PRIMARY KEY (group_id, user_id),
  FOREIGN KEY (tenant_id, group_id) REFERENCES groups (tenant_id, id) ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, user_id) REFERENCES tenant_memberships (tenant_id, user_id)
    ON DELETE CASCADE
);

CREATE TABLE documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  title text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
  source_type text NOT NULL DEFAULT 'upload',
  owner_id uuid NOT NULL,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived', 'deleted')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, owner_id) REFERENCES tenant_memberships (tenant_id, user_id)
);

CREATE TABLE document_acl (
  tenant_id uuid NOT NULL,
  document_id uuid NOT NULL,
  principal_type text NOT NULL CHECK (principal_type IN ('user', 'group', 'workspace')),
  principal_id uuid NOT NULL,
  permission text NOT NULL CHECK (permission IN ('read', 'manage')),
  granted_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (document_id, principal_type, principal_id, permission),
  FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id) ON DELETE CASCADE,
  -- A workspace principal is the tenant itself.
  CHECK (principal_type <> 'workspace' OR principal_id = tenant_id)
);

CREATE TABLE audit_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  actor_id uuid REFERENCES users(id),
  action text NOT NULL,
  resource_type text NOT NULL,
  resource_id text,
  outcome text NOT NULL CHECK (outcome IN ('success', 'denied', 'error')),
  correlation_id text,
  detail jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON audit_events (tenant_id, created_at DESC);

-- Row-level security
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE groups ENABLE ROW LEVEL SECURITY;
ALTER TABLE group_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_acl ENABLE ROW LEVEL SECURITY;
ALTER TABLE invitations ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_events ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenants_read ON tenants FOR SELECT USING (
  id = app_tenant()
  OR id IN (SELECT tenant_id FROM tenant_memberships WHERE user_id = app_user())
);
CREATE POLICY tenants_update ON tenants FOR UPDATE
  USING (id = app_tenant()) WITH CHECK (id = app_tenant());

CREATE POLICY memberships_rw ON tenant_memberships
  USING (tenant_id = app_tenant() OR user_id = app_user())
  WITH CHECK (tenant_id = app_tenant());

CREATE POLICY users_read ON users FOR SELECT USING (
  id = app_user()
  OR id IN (SELECT user_id FROM tenant_memberships WHERE tenant_id = app_tenant())
);
CREATE POLICY users_update ON users FOR UPDATE
  USING (id = app_user()) WITH CHECK (id = app_user());

CREATE POLICY tenant_isolation ON groups
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON group_memberships
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON documents
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON document_acl
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON invitations
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

CREATE POLICY audit_read ON audit_events FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY audit_insert ON audit_events FOR INSERT WITH CHECK (tenant_id = app_tenant());

-- Append-only audit log and no direct writes to users or tenants by the runtime role.
REVOKE UPDATE, DELETE ON audit_events FROM atlas_app;
REVOKE INSERT, DELETE ON users FROM atlas_app;
REVOKE INSERT, DELETE ON tenants FROM atlas_app;

-- Operations that must cross the row-level boundary run as the owner through narrow functions.
-- They take the acting user from the session context, never from a caller-supplied argument,
-- except atlas_resolve_user which runs before any context exists.
CREATE FUNCTION atlas_resolve_user(p_subject text, p_email text, p_name text)
RETURNS uuid LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  INSERT INTO users (identity_subject, email, display_name)
  VALUES (p_subject, p_email, p_name)
  ON CONFLICT (identity_subject)
  DO UPDATE SET email = EXCLUDED.email, display_name = EXCLUDED.display_name
  RETURNING id
$$;

CREATE FUNCTION atlas_create_tenant(p_name text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE t uuid;
BEGIN
  IF app_user() IS NULL THEN
    RAISE EXCEPTION 'no user in session context';
  END IF;
  INSERT INTO tenants (name) VALUES (p_name) RETURNING id INTO t;
  INSERT INTO tenant_memberships (tenant_id, user_id, role) VALUES (t, app_user(), 'admin');
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_type, resource_id, outcome)
  VALUES (t, app_user(), 'workspace.create', 'tenant', t::text, 'success');
  RETURN t;
END $$;

-- Turns pending invitations for a verified email into memberships for the current user.
CREATE FUNCTION atlas_claim_invites(p_verified_email text)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE n integer := 0; inv record;
BEGIN
  IF app_user() IS NULL THEN
    RAISE EXCEPTION 'no user in session context';
  END IF;
  FOR inv IN
    SELECT * FROM invitations
    WHERE status = 'pending' AND expires_at > now() AND lower(email) = lower(p_verified_email)
    FOR UPDATE
  LOOP
    INSERT INTO tenant_memberships (tenant_id, user_id, role)
    VALUES (inv.tenant_id, app_user(), inv.role)
    ON CONFLICT (tenant_id, user_id) DO NOTHING;
    UPDATE invitations SET status = 'accepted' WHERE id = inv.id;
    INSERT INTO audit_events (tenant_id, actor_id, action, resource_type, resource_id, outcome)
    VALUES (inv.tenant_id, app_user(), 'invitation.accept', 'invitation', inv.id::text, 'success');
    n := n + 1;
  END LOOP;
  RETURN n;
END $$;

REVOKE EXECUTE ON FUNCTION atlas_resolve_user(text, text, text) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION atlas_create_tenant(text) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION atlas_claim_invites(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_resolve_user(text, text, text) TO atlas_app;
GRANT EXECUTE ON FUNCTION atlas_create_tenant(text) TO atlas_app;
GRANT EXECUTE ON FUNCTION atlas_claim_invites(text) TO atlas_app;
"""

DOWN = """
DROP FUNCTION atlas_claim_invites(text);
DROP FUNCTION atlas_create_tenant(text);
DROP FUNCTION atlas_resolve_user(text, text, text);
DROP TABLE audit_events, document_acl, documents, group_memberships, groups, invitations,
  tenant_memberships, tenants, users;
DROP FUNCTION app_user();
DROP FUNCTION app_tenant();
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
