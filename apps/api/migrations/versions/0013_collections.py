"""Collections, and the scope a question was asked in.

Design notes
- A collection is a label on documents. It appears in no permission check.
- Membership rows cascade from both sides. Documents are soft-deleted, so their rows stay and
  every query that counts or searches asks for active documents.
- messages.scope holds what a question was limited to, as ids only. Names are looked up each time
  the conversation is read, with the reader's permissions at that moment.

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

UP = """
CREATE TABLE collections (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  created_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id)
);
CREATE UNIQUE INDEX collections_name ON collections (tenant_id, lower(name));

CREATE TABLE collection_documents (
  tenant_id uuid NOT NULL,
  collection_id uuid NOT NULL,
  document_id uuid NOT NULL,
  added_by uuid NOT NULL REFERENCES users(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (collection_id, document_id),
  FOREIGN KEY (tenant_id, collection_id) REFERENCES collections (tenant_id, id)
    ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON collection_documents (tenant_id, document_id);

ALTER TABLE collections ENABLE ROW LEVEL SECURITY;
ALTER TABLE collection_documents ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON collections
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON collection_documents
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

ALTER TABLE messages ADD COLUMN scope jsonb;
"""

DOWN = """
ALTER TABLE messages DROP COLUMN scope;
DROP TABLE collection_documents, collections;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
