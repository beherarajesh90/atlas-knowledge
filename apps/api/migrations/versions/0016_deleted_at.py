"""When a document was deleted.

A replaced document's certified answers stay out of date after the newer document is deleted, but
an answer certified after that deletion was checked against what is there now. Telling the two
apart needs the time of deletion. Documents deleted before this count as deleted now.

Revision ID: 0016
Revises: 0015
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE documents ADD COLUMN deleted_at timestamptz;
UPDATE documents SET deleted_at = now() WHERE status = 'deleted';
"""

DOWN = """
ALTER TABLE documents DROP COLUMN deleted_at;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
