"""Upload limits, personal data hints and a note of which stored files are encrypted.

Revision ID: 0020
Revises: 0019
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE tenant_settings
  ADD COLUMN max_documents int NOT NULL DEFAULT 10000
    CHECK (max_documents BETWEEN 1 AND 1000000),
  ADD COLUMN max_storage_mb int NOT NULL DEFAULT 10240
    CHECK (max_storage_mb BETWEEN 1 AND 10000000);
ALTER TABLE document_versions
  ADD COLUMN sealed boolean NOT NULL DEFAULT false,
  ADD COLUMN pii_hints jsonb;
"""

DOWN = """
ALTER TABLE document_versions DROP COLUMN sealed, DROP COLUMN pii_hints;
ALTER TABLE tenant_settings DROP COLUMN max_documents, DROP COLUMN max_storage_mb;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
