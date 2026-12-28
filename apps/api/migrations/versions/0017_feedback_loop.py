"""Feedback loop: unanswered questions, shared reports and test cases.

Design notes
- A content gap holds a question, its embedding and the day. It has no user, no conversation and
  no time of day on purpose.
- A shared report is a copy the person chose to make. It keeps a reference to the message only
  so that deleting the conversation removes it; the reference is never returned by the API.
- A test case made from a report or a gap goes when that goes, unless the curator rewrote the
  question, in which case it was never linked.
- A case's documents decide who may see it. `cite` marks the ones an answer must cite; the
  others are what a report rested on, which protect the case all the same.
- Content gaps expire. The app role has no tenant at maintenance time, so expiry goes through one
  narrow function, as usage retention does.

Revision ID: 0017
Revises: 0016
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE tenant_settings ADD COLUMN collect_gaps boolean NOT NULL DEFAULT false;

CREATE TABLE content_gaps (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  question text NOT NULL CHECK (char_length(question) BETWEEN 1 AND 2000),
  embedding real[] NOT NULL,
  model text NOT NULL,
  day date NOT NULL DEFAULT current_date,
  UNIQUE (tenant_id, id)
);
CREATE INDEX ON content_gaps (tenant_id, day DESC);
CREATE INDEX ON content_gaps (day);

CREATE TABLE feedback_reports (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  message_id uuid NOT NULL UNIQUE,
  question text NOT NULL,
  answer text NOT NULL,
  status text NOT NULL CHECK (status IN ('complete', 'abstained', 'ungrounded')),
  day date NOT NULL DEFAULT current_date,
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, message_id) REFERENCES messages (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON feedback_reports (tenant_id, day DESC);

CREATE TABLE report_sources (
  tenant_id uuid NOT NULL,
  report_id uuid NOT NULL,
  rank int NOT NULL,
  document_id uuid NOT NULL,
  chunk_id uuid,
  cited boolean NOT NULL DEFAULT false,
  passage text,
  PRIMARY KEY (report_id, rank),
  FOREIGN KEY (tenant_id, report_id) REFERENCES feedback_reports (tenant_id, id)
    ON DELETE CASCADE
);
CREATE INDEX ON report_sources (tenant_id, document_id);

CREATE TABLE eval_cases (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  question text NOT NULL CHECK (char_length(question) BETWEEN 1 AND 2000),
  expected text CHECK (char_length(expected) BETWEEN 1 AND 500),
  should_abstain boolean NOT NULL,
  report_id uuid,
  gap_id uuid,
  created_by uuid REFERENCES users(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (should_abstain = (expected IS NULL)),
  UNIQUE (tenant_id, id),
  FOREIGN KEY (tenant_id, report_id) REFERENCES feedback_reports (tenant_id, id)
    ON DELETE CASCADE,
  FOREIGN KEY (tenant_id, gap_id) REFERENCES content_gaps (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON eval_cases (tenant_id, created_at DESC);

CREATE TABLE eval_case_documents (
  tenant_id uuid NOT NULL,
  case_id uuid NOT NULL,
  document_id uuid NOT NULL,
  cite boolean NOT NULL DEFAULT true,
  PRIMARY KEY (case_id, document_id),
  FOREIGN KEY (tenant_id, case_id) REFERENCES eval_cases (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON eval_case_documents (tenant_id, document_id);

ALTER TABLE content_gaps ENABLE ROW LEVEL SECURITY;
ALTER TABLE feedback_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE report_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE eval_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE eval_case_documents ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON content_gaps
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON feedback_reports
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON report_sources
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON eval_cases
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
CREATE POLICY tenant_isolation ON eval_case_documents
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

CREATE FUNCTION atlas_prune_gaps(p_before date) RETURNS bigint
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH gone AS (DELETE FROM content_gaps WHERE day < p_before RETURNING 1)
  SELECT count(*) FROM gone
$$;
REVOKE EXECUTE ON FUNCTION atlas_prune_gaps(date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_prune_gaps(date) TO atlas_app;

-- Someone who leaves can no longer take a shared copy back, so their copies go. A report has no
-- owner column and an admin can't read messages, hence a function, which does nothing unless the
-- caller is an admin of the workspace.
CREATE FUNCTION atlas_forget_reports(p_user uuid) RETURNS bigint
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH gone AS (
    DELETE FROM feedback_reports r USING messages m
    WHERE r.message_id = m.id AND r.tenant_id = m.tenant_id AND m.user_id = p_user
      AND r.tenant_id = app_tenant()
      AND EXISTS (SELECT 1 FROM tenant_memberships a WHERE a.tenant_id = app_tenant()
        AND a.user_id = app_user() AND a.role = 'admin' AND a.status = 'active')
    RETURNING 1
  )
  SELECT count(*) FROM gone
$$;
REVOKE EXECUTE ON FUNCTION atlas_forget_reports(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_forget_reports(uuid) TO atlas_app;
"""

DOWN = """
DROP FUNCTION atlas_forget_reports(uuid);
DROP FUNCTION atlas_prune_gaps(date);
DROP TABLE eval_case_documents, eval_cases, report_sources, feedback_reports, content_gaps;
ALTER TABLE tenant_settings DROP COLUMN collect_gaps;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
