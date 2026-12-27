"""SQL predicates for document access. Aliases: d = documents, a = document_acl.

These run under row-level security, so tenant scoping is already enforced by the database; the
predicates add the per-document rules on top.
"""

_PRINCIPAL_MATCH = """(
  a.principal_type = 'workspace'
  OR (a.principal_type = 'user' AND a.principal_id = app_user())
  OR (a.principal_type = 'group' AND a.principal_id IN
        (SELECT group_id FROM group_memberships WHERE user_id = app_user()))
)"""

CAN_READ = f"""(d.owner_id = app_user() OR EXISTS (
  SELECT 1 FROM document_acl a
  WHERE a.document_id = d.id AND a.permission IN ('read', 'manage') AND {_PRINCIPAL_MATCH}))"""

# The version of a document that may be shown now, to someone who may read it. Also uses
# v = document_versions.
SHOWN_NOW = f"d.status = 'active' AND d.current_version_id = v.id AND {CAN_READ}"

CAN_MANAGE = f"""(d.owner_id = app_user() OR EXISTS (
  SELECT 1 FROM document_acl a
  WHERE a.document_id = d.id AND a.permission = 'manage' AND {_PRINCIPAL_MATCH}))"""
