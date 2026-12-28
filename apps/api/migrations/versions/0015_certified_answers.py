"""Certified answers.

Design notes
- A certified answer is text taken from documents, so it keeps every passage behind it, and it
  exists for a person only while they can read all of those documents. Row-level security keeps
  it inside the workspace; the per-document rule is applied by the queries.
- certified_sources keeps the version and passage that were checked, so a later change to a
  document can be seen without a background job.
- messages.certified_id has no foreign key on purpose: an old conversation has to keep knowing
  that what it showed was certified after the certified answer is gone.

Revision ID: 0015
Revises: 0014
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

UP = """
CREATE TABLE certified_answers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  content text NOT NULL CHECK (char_length(content) BETWEEN 1 AND 8000),
  created_by uuid REFERENCES users(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  review_by date NOT NULL,
  retired_at timestamptz,
  UNIQUE (tenant_id, id)
);
CREATE INDEX ON certified_answers (tenant_id, created_at DESC);

CREATE TABLE certified_questions (
  tenant_id uuid NOT NULL,
  certified_id uuid NOT NULL,
  position int NOT NULL,
  wording text NOT NULL CHECK (char_length(wording) BETWEEN 1 AND 2000),
  normalised text NOT NULL,
  PRIMARY KEY (certified_id, position),
  FOREIGN KEY (tenant_id, certified_id) REFERENCES certified_answers (tenant_id, id)
    ON DELETE CASCADE
);
CREATE INDEX ON certified_questions (tenant_id, md5(normalised));

CREATE TABLE certified_sources (
  tenant_id uuid NOT NULL,
  certified_id uuid NOT NULL,
  rank int NOT NULL,
  document_id uuid NOT NULL,
  version_id uuid,
  chunk_id uuid,
  cited boolean NOT NULL DEFAULT false,
  inherited boolean NOT NULL DEFAULT false,
  score real,
  similarity real,
  PRIMARY KEY (certified_id, rank),
  FOREIGN KEY (tenant_id, certified_id) REFERENCES certified_answers (tenant_id, id)
    ON DELETE CASCADE
);
CREATE INDEX ON certified_sources (tenant_id, document_id);

ALTER TABLE certified_answers ENABLE ROW LEVEL SECURITY;
ALTER TABLE certified_questions ENABLE ROW LEVEL SECURITY;
ALTER TABLE certified_sources ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON certified_answers
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON certified_questions
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON certified_sources
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

ALTER TABLE messages ADD COLUMN certified_id uuid;
"""

DOWN = """
ALTER TABLE messages DROP COLUMN certified_id;
DROP TABLE certified_sources, certified_questions, certified_answers;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
