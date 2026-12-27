"""Research mode: the workspace switch and its limits, the trace, and title-only dependencies.

Design notes
- tenant_settings gets the switch (off by default) and the per-question limits.
- messages records which mode wrote an answer, and the steps research took. The trace holds words
  the model may have taken from documents, so it is shown or withheld with the answer.
- answer_sources.chunk_id may now be null: a document whose title the model was shown has no
  passage, but losing access to it must still withhold the answer. Downgrading deletes the
  answers that have such a row, because keeping them would drop the check.

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE tenant_settings
  ADD COLUMN research_enabled boolean NOT NULL DEFAULT false,
  ADD COLUMN research_max_calls int NOT NULL DEFAULT 6
    CHECK (research_max_calls BETWEEN 1 AND 100),
  ADD COLUMN research_max_seconds int NOT NULL DEFAULT 60
    CHECK (research_max_seconds BETWEEN 5 AND 3600),
  ADD COLUMN research_max_tokens int NOT NULL DEFAULT 60000
    CHECK (research_max_tokens BETWEEN 25000 AND 2000000);

ALTER TABLE messages
  ADD COLUMN mode text NOT NULL DEFAULT 'normal' CHECK (mode IN ('normal', 'research')),
  ADD COLUMN trace jsonb;

ALTER TABLE answer_sources ALTER COLUMN chunk_id DROP NOT NULL;
"""

DOWN = """
DELETE FROM messages WHERE id IN (SELECT message_id FROM answer_sources WHERE chunk_id IS NULL);
ALTER TABLE answer_sources ALTER COLUMN chunk_id SET NOT NULL;
ALTER TABLE messages DROP COLUMN mode, DROP COLUMN trace;
ALTER TABLE tenant_settings DROP COLUMN research_enabled, DROP COLUMN research_max_calls,
  DROP COLUMN research_max_seconds, DROP COLUMN research_max_tokens;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
