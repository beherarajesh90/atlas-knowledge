"""Conversations, messages and the passages behind each answer.

Design notes
- A conversation belongs to one user. Row-level security requires the workspace and the user, so
  admins and auditors cannot read someone else's chat even through a bug in a query.
- answer_sources lists every passage the model was shown for an answer, cited or not. It stores
  ids only, never text, and has no foreign key to documents or chunks on purpose: deleting or
  reprocessing a document must not remove the rows that tell us the answer used it. Reading a
  conversation rechecks the caller's access to those documents and fails closed when one is gone.
- messages keeps what is needed to explain an answer later (model, prompt version, token counts,
  latency) and an explicit status, so a cancelled or failed generation is visible, not silent.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UP = """
CREATE TABLE conversations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id)
);
CREATE INDEX ON conversations (tenant_id, user_id, updated_at DESC);

CREATE TABLE messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  seq bigint GENERATED ALWAYS AS IDENTITY,
  tenant_id uuid NOT NULL,
  user_id uuid NOT NULL,
  conversation_id uuid NOT NULL,
  role text NOT NULL CHECK (role IN ('user', 'assistant')),
  content text NOT NULL,
  status text NOT NULL DEFAULT 'complete'
    CHECK (status IN ('complete', 'abstained', 'ungrounded', 'failed', 'cancelled')),
  model text,
  prompt_version text,
  prompt_tokens int,
  completion_tokens int,
  latency_ms int,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, conversation_id) REFERENCES conversations (tenant_id, id)
    ON DELETE CASCADE
);
CREATE INDEX ON messages (conversation_id, seq);

CREATE TABLE answer_sources (
  message_id uuid NOT NULL,
  tenant_id uuid NOT NULL,
  user_id uuid NOT NULL,
  rank int NOT NULL,
  document_id uuid NOT NULL,
  chunk_id uuid NOT NULL,
  cited boolean NOT NULL DEFAULT false,
  score real,
  similarity real,
  PRIMARY KEY (message_id, rank),
  FOREIGN KEY (tenant_id, message_id) REFERENCES messages (tenant_id, id) ON DELETE CASCADE
);

ALTER TABLE conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE answer_sources ENABLE ROW LEVEL SECURITY;
CREATE POLICY owner_only ON conversations
  USING (tenant_id = app_tenant() AND user_id = app_user())
  WITH CHECK (tenant_id = app_tenant() AND user_id = app_user());
CREATE POLICY owner_only ON messages
  USING (tenant_id = app_tenant() AND user_id = app_user())
  WITH CHECK (tenant_id = app_tenant() AND user_id = app_user());
CREATE POLICY owner_only ON answer_sources
  USING (tenant_id = app_tenant() AND user_id = app_user())
  WITH CHECK (tenant_id = app_tenant() AND user_id = app_user());
"""

DOWN = """
DROP TABLE answer_sources, messages, conversations;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
