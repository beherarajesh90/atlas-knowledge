"""Review dates and replaced documents.

Design notes
- replaced_by points from an old document to the newer one. It only changes what search and
  answers return to people who can read the newer document; for everyone else nothing changes,
  because even a label would tell them the newer one exists.
- A replacement has to be a later document than the one it replaces (checked by the API), so no
  chain of links can form a loop without anyone having to walk hidden links to find out.

Revision ID: 0014
Revises: 0013
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE documents
  ADD COLUMN review_by date,
  ADD COLUMN replaced_by uuid,
  ADD CONSTRAINT documents_replaced_by_fk FOREIGN KEY (tenant_id, replaced_by)
    REFERENCES documents (tenant_id, id) ON DELETE SET NULL (replaced_by),
  ADD CONSTRAINT documents_not_replaced_by_itself CHECK (replaced_by <> id);
CREATE INDEX ON documents (tenant_id, replaced_by) WHERE replaced_by IS NOT NULL;
"""

DOWN = """
ALTER TABLE documents DROP COLUMN replaced_by, DROP COLUMN review_by;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
