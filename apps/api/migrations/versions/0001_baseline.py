"""Baseline: default privileges for the runtime role.

Tables created by atlas_owner become usable by atlas_app automatically. Row-level security is
enabled per table in the migration that creates the table (Phase 1), so the grant alone never
exposes tenant data: atlas_app has NOBYPASSRLS.

Revision ID: 0001
Revises:
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE atlas_owner IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO atlas_app"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE atlas_owner IN SCHEMA public "
        "GRANT USAGE, SELECT ON SEQUENCES TO atlas_app"
    )


def downgrade() -> None:
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE atlas_owner IN SCHEMA public "
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM atlas_app"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE atlas_owner IN SCHEMA public "
        "REVOKE USAGE, SELECT ON SEQUENCES FROM atlas_app"
    )
