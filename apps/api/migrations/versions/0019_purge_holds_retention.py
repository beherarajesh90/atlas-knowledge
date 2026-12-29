"""Purging deleted documents, legal holds and conversation retention.

Design notes
- A purged document keeps its row as a marker, so ids in audit events and records still resolve.
- Conversations are owner-only under row-level security, so the maintenance service can't touch
  them as itself. Narrow SECURITY DEFINER functions do what it needs, and each refuses on its own
  when the document isn't deleted or a hold is in place.
- purge_records says what happened to each document. A check that fails is retried.

Revision ID: 0019
Revises: 0018
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

UP = """
ALTER TABLE tenant_settings
  ADD COLUMN purge_after_days int NOT NULL DEFAULT 7 CHECK (purge_after_days BETWEEN 1 AND 3650),
  ADD COLUMN retention_days int NOT NULL DEFAULT 0 CHECK (retention_days BETWEEN 0 AND 3650),
  ADD COLUMN held_at timestamptz;
ALTER TABLE documents
  ADD COLUMN held_at timestamptz,
  ADD COLUMN purge_requested_at timestamptz,
  ADD COLUMN purged_at timestamptz;
-- Set when a purge replaced an answer's text with a note. It has no sources any more, which
-- would otherwise make it look unverifiable and hide the note.
ALTER TABLE messages ADD COLUMN removed_at timestamptz;
-- Nothing deleted before this version is old enough to be purged on the day of the upgrade.
UPDATE documents SET deleted_at = now() WHERE status = 'deleted';

CREATE TABLE purge_records (
  document_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  deleted_at timestamptz,
  tried_at timestamptz NOT NULL DEFAULT now(),
  checked boolean NOT NULL,
  problem text,
  attempts int NOT NULL DEFAULT 1,
  next_try_at timestamptz,
  FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX ON purge_records (tenant_id, tried_at DESC);
ALTER TABLE purge_records ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON purge_records
  USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant());

CREATE FUNCTION atlas_due_purges(p_limit int)
RETURNS TABLE (tenant_id uuid, document_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT d.tenant_id, d.id FROM documents d
  LEFT JOIN tenant_settings s ON s.tenant_id = d.tenant_id
  LEFT JOIN purge_records r ON r.document_id = d.id
  WHERE d.status = 'deleted' AND d.held_at IS NULL AND s.held_at IS NULL
    AND (d.purged_at IS NULL OR r.document_id IS NULL OR NOT r.checked)
    AND (r.next_try_at IS NULL OR r.next_try_at < now())
    AND (d.purged_at IS NOT NULL OR d.purge_requested_at IS NOT NULL
         OR d.deleted_at < now() - make_interval(days => coalesce(s.purge_after_days, 7)))
  ORDER BY r.attempts NULLS FIRST, d.deleted_at
  LIMIT p_limit
$$;

CREATE FUNCTION atlas_may_purge(p_tenant uuid, p_document uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM documents d WHERE d.tenant_id = p_tenant AND d.id = p_document
                   AND d.status = 'deleted' AND d.held_at IS NULL)
     AND NOT EXISTS (SELECT 1 FROM tenant_settings s
                      WHERE s.tenant_id = p_tenant AND s.held_at IS NOT NULL)
$$;

-- Saved answers that rested on the document, in everyone's conversations. The questions are the
-- person's own words and stay.
CREATE FUNCTION atlas_purge_answers(p_tenant uuid, p_document uuid) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  used uuid[];
BEGIN
  IF NOT atlas_may_purge(p_tenant, p_document) THEN
    RAISE EXCEPTION 'this document may not be purged';
  END IF;
  SELECT coalesce(array_agg(DISTINCT a.message_id), '{}') INTO used FROM answer_sources a
    WHERE a.tenant_id = p_tenant AND a.document_id = p_document;
  DELETE FROM answer_sources a WHERE a.tenant_id = p_tenant AND a.message_id = ANY (used);
  UPDATE messages m SET content = '[Removed: a document behind this answer was deleted.]',
      trace = NULL, certified_id = NULL, removed_at = now()
    WHERE m.tenant_id = p_tenant AND m.id = ANY (used);
  RETURN cardinality(used);
END $$;

-- A count only, for the check after a purge.
CREATE FUNCTION atlas_answers_using(p_tenant uuid, p_document uuid) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT count(*) FROM answer_sources a
  WHERE a.tenant_id = p_tenant AND a.document_id = p_document
$$;

-- A typed comment on an answer goes with its conversation; the rating itself stays. Feedback has
-- no foreign key to messages, so nothing else would remove it.
CREATE FUNCTION atlas_apply_retention() RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
  t uuid;
  removed int;
  total int := 0;
BEGIN
  FOR t IN SELECT tenant_id FROM tenant_settings WHERE retention_days > 0 ORDER BY tenant_id LOOP
    -- A hold or a new retention period being saved right now is waited for, and then seen.
    PERFORM pg_advisory_xact_lock_shared(hashtextextended('atlas-hold:' || t::text, 0));
    WITH old AS (
      SELECT c.tenant_id, c.id FROM conversations c
      JOIN tenant_settings s ON s.tenant_id = c.tenant_id
      WHERE s.tenant_id = t AND s.retention_days > 0 AND s.held_at IS NULL
        AND c.updated_at < now() - make_interval(days => s.retention_days)
      FOR UPDATE OF c
    ), comments AS (
      UPDATE message_feedback f SET comment = NULL FROM messages m, old
      WHERE m.tenant_id = old.tenant_id AND m.conversation_id = old.id
        AND f.message_id = m.id AND f.comment IS NOT NULL
    ), gone AS (
      DELETE FROM conversations c USING old
      WHERE c.tenant_id = old.tenant_id AND c.id = old.id RETURNING 1
    )
    SELECT count(*) INTO removed FROM gone;
    total := total + removed;
  END LOOP;
  RETURN total;
END $$;

REVOKE EXECUTE ON FUNCTION atlas_due_purges(int), atlas_may_purge(uuid, uuid),
  atlas_purge_answers(uuid, uuid), atlas_answers_using(uuid, uuid), atlas_apply_retention()
  FROM PUBLIC;
GRANT EXECUTE ON FUNCTION atlas_due_purges(int), atlas_purge_answers(uuid, uuid),
  atlas_answers_using(uuid, uuid), atlas_apply_retention() TO atlas_app;
"""

DOWN = """
DROP FUNCTION atlas_apply_retention();
DROP FUNCTION atlas_answers_using(uuid, uuid);
DROP FUNCTION atlas_purge_answers(uuid, uuid);
DROP FUNCTION atlas_may_purge(uuid, uuid);
DROP FUNCTION atlas_due_purges(int);
DROP TABLE purge_records;
ALTER TABLE messages DROP COLUMN removed_at;
ALTER TABLE documents DROP COLUMN held_at, DROP COLUMN purge_requested_at, DROP COLUMN purged_at;
ALTER TABLE tenant_settings DROP COLUMN purge_after_days, DROP COLUMN retention_days,
  DROP COLUMN held_at;
"""


def upgrade() -> None:
    op.execute(UP)


def downgrade() -> None:
    op.execute(DOWN)
