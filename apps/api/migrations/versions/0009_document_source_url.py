"""Remember where a document version came from when it was made from a web address.

Revision ID: 0009
Revises: 0008
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE document_versions ADD COLUMN source_url text, ADD COLUMN fetched_at timestamptz;
"""

DOWN = """
ALTER TABLE document_versions DROP COLUMN source_url, DROP COLUMN fetched_at;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
