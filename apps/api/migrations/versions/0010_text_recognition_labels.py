"""Mark passages that were recognised from pixels, and keep notes about pages that were not read.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE chunks ADD COLUMN extraction text CHECK (extraction IN ('ocr'));
ALTER TABLE document_versions ADD COLUMN parse_notes text;
"""

DOWN = """
ALTER TABLE chunks DROP COLUMN extraction;
ALTER TABLE document_versions DROP COLUMN parse_notes;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
