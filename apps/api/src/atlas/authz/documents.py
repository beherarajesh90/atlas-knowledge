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


def owns(alias: str) -> str:
    """Ownership that gives access. A synced document's owner is whoever it is filed under, and
    only the source says who may read it."""
    return f"({alias}.owner_id = app_user() AND {alias}.source_type <> 'connector')"


def can_read(alias: str) -> str:
    """CAN_READ for a documents table under another alias."""
    return f"""({owns(alias)} OR EXISTS (
  SELECT 1 FROM document_acl a
  WHERE a.document_id = {alias}.id AND a.permission IN ('read', 'manage')
    AND {_PRINCIPAL_MATCH}))"""


CAN_READ = can_read("d")

# True when `d` has a replacement the caller can read and that is ready to be used instead. For
# anyone else it is false, so a hidden newer document changes nothing they see.
REPLACED = f"""EXISTS (SELECT 1 FROM documents newer
  WHERE newer.id = d.replaced_by AND newer.tenant_id = d.tenant_id AND newer.status = 'active'
    AND newer.current_version_id IS NOT NULL AND {can_read("newer")})"""

# The review date of `d` has passed.
OVERDUE = "COALESCE(d.review_by < current_date, false)"

# The version of a document that may be shown now, to someone who may read it. Also uses
# v = document_versions.
SHOWN_NOW = f"d.status = 'active' AND d.current_version_id = v.id AND {CAN_READ}"

CAN_MANAGE = f"""({owns("d")} OR EXISTS (
  SELECT 1 FROM document_acl a
  WHERE a.document_id = d.id AND a.permission = 'manage' AND {_PRINCIPAL_MATCH}))"""
