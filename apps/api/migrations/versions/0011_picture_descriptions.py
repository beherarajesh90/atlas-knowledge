"""Descriptions of pictures written by a model, and the workspace switch for them.

Design notes
- chunks.extraction may now also be 'described': a passage a model wrote about a picture.
- tenant_settings gets describe_images (off by default), the destination the admin confirmed
  (describe_images_to: provider, host and model) and a daily cap on descriptions. The switch counts
  as on only while the server's destination is still the confirmed one.
- document_versions.description_model records which model wrote the descriptions of a version, or
  stays empty when none were written.
- description_events is a record of every call to the vision model, like usage_events is for
  answers, but kept apart so descriptions never count against a person's question limit. It holds
  no text and no picture.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE chunks DROP CONSTRAINT chunks_extraction_check;
ALTER TABLE chunks ADD CONSTRAINT chunks_extraction_check
  CHECK (extraction IN ('ocr', 'described'));

ALTER TABLE tenant_settings
  ADD COLUMN describe_images boolean NOT NULL DEFAULT false,
  ADD COLUMN describe_images_to text,
  ADD COLUMN describe_images_per_day int NOT NULL DEFAULT 200
    CHECK (describe_images_per_day BETWEEN 1 AND 100000);

ALTER TABLE document_versions ADD COLUMN description_model text;

CREATE TABLE description_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  version_id uuid,
  status text NOT NULL CHECK (status IN ('described', 'not_a_chart', 'failed')),
  model text NOT NULL,
  prompt_tokens int,
  completion_tokens int,
  cost_usd numeric(14, 8),
  cost_source text CHECK (cost_source IN ('provider', 'price_table', 'local', 'unknown')),
  latency_ms int,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON description_events (tenant_id, created_at DESC);
ALTER TABLE description_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_rw ON description_events
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());
-- A record: the app can add to it, never remove from it.
REVOKE DELETE ON description_events FROM atlas_app;
"""

DOWN = """
DROP TABLE description_events;
ALTER TABLE document_versions DROP COLUMN description_model;
ALTER TABLE tenant_settings DROP COLUMN describe_images, DROP COLUMN describe_images_to,
  DROP COLUMN describe_images_per_day;
ALTER TABLE chunks DROP CONSTRAINT chunks_extraction_check;
ALTER TABLE chunks ADD CONSTRAINT chunks_extraction_check CHECK (extraction IN ('ocr'));
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
