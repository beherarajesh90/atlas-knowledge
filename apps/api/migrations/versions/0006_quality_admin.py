"""Usage records, answer feedback, workspace settings and stored evaluation runs.

Design notes
- usage_events is its own table, not a view over messages. Messages are private to their owner and
  disappear when a conversation is deleted, but a bill and a rate limit must not. It holds no text:
  who asked, when, which model, token counts, the cost and how it ended.
- message_feedback copies the model and prompt version when it is written, so a workspace admin can
  see ratings and reasons without ever being able to read the question or the answer. Only the
  author can change or remove a rating.
- tenant_settings holds the limits and the chosen model name. The provider address and the key
  stay in the server environment, so no workspace can point the API at another host.
- eval_runs stores the results a runner uploads. Admins and knowledge managers can read them.

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

UP = """
CREATE TABLE usage_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind text NOT NULL DEFAULT 'answer',
  status text NOT NULL DEFAULT 'started'
    CHECK (status IN ('started', 'complete', 'abstained', 'ungrounded', 'failed', 'cancelled')),
  model text,
  prompt_tokens int,
  completion_tokens int,
  tokens_estimated boolean NOT NULL DEFAULT false,
  cost_usd numeric(14, 8),
  cost_source text CHECK (cost_source IN ('provider', 'price_table', 'local', 'unknown')),
  latency_ms int,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON usage_events (tenant_id, created_at DESC);
CREATE INDEX ON usage_events (tenant_id, user_id, created_at DESC);

CREATE TABLE message_feedback (
  message_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  rating smallint NOT NULL CHECK (rating IN (-1, 1)),
  reason text CHECK (reason IN ('wrong', 'incomplete', 'wrong_source', 'unclear', 'other')),
  comment text CHECK (char_length(comment) <= 500),
  model text,
  prompt_version text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON message_feedback (tenant_id, created_at DESC);

CREATE TABLE tenant_settings (
  tenant_id uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
  answers_per_user_hour int NOT NULL DEFAULT 60 CHECK (answers_per_user_hour BETWEEN 1 AND 10000),
  answers_per_tenant_day int NOT NULL DEFAULT 2000
    CHECK (answers_per_tenant_day BETWEEN 1 AND 1000000),
  answer_model text CHECK (char_length(answer_model) <= 200),
  updated_by uuid REFERENCES users(id) ON DELETE SET NULL,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE eval_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  created_by uuid REFERENCES users(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  dataset text NOT NULL,
  dataset_hash text,
  label text NOT NULL DEFAULT '',
  model text,
  prompt_version text,
  answer_min_similarity real,
  git_commit text,
  summary jsonb NOT NULL,
  cases jsonb NOT NULL
);
CREATE INDEX ON eval_runs (tenant_id, created_at DESC);

ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE message_feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE eval_runs ENABLE ROW LEVEL SECURITY;

CREATE POLICY tenant_rw ON usage_events
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_rw ON tenant_settings
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_rw ON eval_runs
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

-- Anyone in the workspace can be read by the admin summary, but only the author can write.
CREATE POLICY tenant_read ON message_feedback FOR SELECT USING (tenant_id = app_tenant());
CREATE POLICY owner_insert ON message_feedback FOR INSERT
  WITH CHECK (tenant_id = app_tenant() AND user_id = app_user());
CREATE POLICY owner_update ON message_feedback FOR UPDATE
  USING (tenant_id = app_tenant() AND user_id = app_user())
  WITH CHECK (tenant_id = app_tenant() AND user_id = app_user());
CREATE POLICY owner_delete ON message_feedback FOR DELETE
  USING (tenant_id = app_tenant() AND user_id = app_user());

-- Usage is a record: the app can add and finish it, never remove it.
REVOKE DELETE ON usage_events FROM atlas_app;
"""

DOWN = """
DROP TABLE eval_runs, tenant_settings, message_feedback, usage_events;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
