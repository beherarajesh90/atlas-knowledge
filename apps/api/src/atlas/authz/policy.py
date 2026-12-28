"""Pure authorization rules. No I/O, so every rule is unit-testable.

Least privilege: admins manage people and access but do not read document content through their
role. Auditors see metadata and the audit log, never document or conversation content.
"""

from typing import Literal

Role = Literal["admin", "knowledge_manager", "employee", "auditor"]
ROLES: tuple[str, ...] = ("admin", "knowledge_manager", "employee", "auditor")


def can_manage_workspace(role: str) -> bool:
    return role == "admin"


def can_list_groups(role: str) -> bool:
    return role in ("admin", "knowledge_manager")


def can_create_document(role: str) -> bool:
    return role in ("admin", "knowledge_manager")


def can_certify(role: str) -> bool:
    """Certify answers and look after them. The right to read the documents is checked too."""
    return role in ("admin", "knowledge_manager")


def can_curate_collections(role: str) -> bool:
    """Creating collections and putting documents in them."""
    return role in ("admin", "knowledge_manager")


def can_view_audit_log(role: str) -> bool:
    return role in ("admin", "auditor")


def can_view_document_metadata_admin(role: str) -> bool:
    return role in ("admin", "auditor")


def can_view_usage(role: str) -> bool:
    return role in ("admin", "auditor")


def can_manage_settings(role: str) -> bool:
    return role == "admin"


def can_view_quality(role: str) -> bool:
    """Feedback reasons and evaluation runs. Auditors are left out: feedback comments are free
    text written by employees about their own questions."""
    return role in ("admin", "knowledge_manager")


def can_read_content_by_role(role: str) -> bool:
    """False for auditors. Everyone else still needs an ACL grant or ownership."""
    return role != "auditor"
