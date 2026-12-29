"""Groups kept in step with the identity provider, and service accounts.

Design notes
- A linked group takes its members from the `groups` claim of each person's newest token. The
  change crosses workspaces, and a person may only see their own, so one narrow function does it
  for the user in the session context.
- A service account is a user nobody can sign in as. An admin makes it through a second narrow
  function, because the runtime role can't insert users.

Revision ID: 0021
Revises: 0020
"""

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE users
  ADD COLUMN kind text NOT NULL DEFAULT 'person' CHECK (kind IN ('person', 'service')),
  ADD COLUMN groups_token_at timestamptz;
ALTER TABLE groups
  ADD COLUMN external_name text CHECK (char_length(external_name) BETWEEN 1 AND 200);
CREATE UNIQUE INDEX groups_external_name ON groups (tenant_id, external_name);

CREATE FUNCTION atlas_sync_groups(p_groups text[], p_token_at timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  IF app_user() IS NULL THEN
    RAISE EXCEPTION 'no user in session context';
  END IF;
  -- An older token, or the same one again, changes nothing.
  UPDATE users SET groups_token_at = p_token_at WHERE id = app_user() AND kind = 'person'
    AND (groups_token_at IS NULL OR groups_token_at < p_token_at);
  IF NOT FOUND THEN
    RETURN;
  END IF;

  WITH gone AS (
    DELETE FROM group_memberships gm USING groups g
    WHERE gm.group_id = g.id AND gm.user_id = app_user() AND g.external_name IS NOT NULL
      AND NOT (g.external_name = ANY(p_groups))
    RETURNING gm.tenant_id, gm.group_id
  )
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_type, resource_id, outcome)
  SELECT tenant_id, app_user(), 'group.sync_remove', 'group', group_id::text, 'success' FROM gone;

  -- FOR SHARE waits for an admin who is changing a link, then reads the new name.
  WITH added AS (
    INSERT INTO group_memberships (tenant_id, group_id, user_id)
    SELECT g.tenant_id, g.id, app_user() FROM groups g
    JOIN tenant_memberships m ON m.tenant_id = g.tenant_id AND m.user_id = app_user()
      AND m.status = 'active'
    WHERE g.external_name = ANY(p_groups)
    FOR SHARE OF g
    ON CONFLICT DO NOTHING
    RETURNING tenant_id, group_id
  )
  INSERT INTO audit_events (tenant_id, actor_id, action, resource_type, resource_id, outcome)
  SELECT tenant_id, app_user(), 'group.sync_add', 'group', group_id::text, 'success' FROM added;
END $$;

CREATE FUNCTION atlas_create_service_account(p_name text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE u uuid := gen_random_uuid();
BEGIN
  IF NOT EXISTS (SELECT 1 FROM tenant_memberships WHERE tenant_id = app_tenant()
      AND user_id = app_user() AND role = 'admin' AND status = 'active') THEN
    RAISE EXCEPTION 'only a workspace admin can add a service account';
  END IF;
  INSERT INTO users (id, identity_subject, email, display_name, kind)
  VALUES (u, 'service:' || u::text, 'service-' || left(u::text, 8) || '@service.invalid',
    p_name, 'service');
  INSERT INTO tenant_memberships (tenant_id, user_id, role)
  VALUES (app_tenant(), u, 'employee');
  RETURN u;
END $$;

CREATE FUNCTION atlas_workspaces_created()
RETURNS integer LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT count(*)::integer FROM audit_events
  WHERE actor_id = app_user() AND action = 'workspace.create'
$$;

REVOKE EXECUTE ON FUNCTION atlas_workspaces_created() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_workspaces_created() TO atlas_app;
REVOKE EXECUTE ON FUNCTION atlas_sync_groups(text[], timestamptz) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION atlas_create_service_account(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_sync_groups(text[], timestamptz) TO atlas_app;
GRANT EXECUTE ON FUNCTION atlas_create_service_account(text) TO atlas_app;
"""

# Service accounts can't be told apart without the column that marks them, so they leave their
# workspaces, lose what was shared with them and are disabled. Linked groups are emptied: without
# the link nothing would take people out of them again.
DOWN = """
DROP FUNCTION atlas_workspaces_created();
DROP FUNCTION atlas_create_service_account(text);
DROP FUNCTION atlas_sync_groups(text[], timestamptz);
DELETE FROM document_acl WHERE principal_type = 'user'
  AND principal_id IN (SELECT id FROM users WHERE kind = 'service');
DELETE FROM tenant_memberships WHERE user_id IN (SELECT id FROM users WHERE kind = 'service');
UPDATE users SET status = 'disabled' WHERE kind = 'service';
UPDATE api_keys k SET revoked_at = now() FROM users u, group_memberships gm, groups g
  WHERE u.id = k.user_id AND gm.user_id = k.user_id AND gm.tenant_id = k.tenant_id
    AND g.id = gm.group_id AND g.external_name IS NOT NULL AND k.revoked_at IS NULL
    AND (u.groups_token_at IS NULL OR u.groups_token_at <= now() - interval '24 hours');
DELETE FROM group_memberships
  WHERE group_id IN (SELECT id FROM groups WHERE external_name IS NOT NULL);
DROP INDEX groups_external_name;
ALTER TABLE groups DROP COLUMN external_name;
ALTER TABLE users DROP COLUMN kind, DROP COLUMN groups_token_at;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
