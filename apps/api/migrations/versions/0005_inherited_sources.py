"""Mark answer sources that reached an answer through conversation history.

A later answer can restate content from an earlier turn that the model was shown as history.
Revoking the document behind that earlier turn must hide the later answer too, so the later
answer records the earlier turn's sources as well, flagged `inherited` so they are checked but not
displayed as its own citations.

Revision ID: 0005
Revises: 0004
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE answer_sources ADD COLUMN inherited boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE answer_sources DROP COLUMN inherited")
