-- PROPOSED contract v5: requires the three owners' approval before merge.
-- Keep the immutable body-free delivery ledger across content purges. Historical
-- revision IDs are receipts, not authority to fetch the deleted revision. Retaining
-- these rows preserves token/entry spending and no-repeat state without new counters.
CREATE TABLE card_delivery_v5 (
 delivery_id TEXT PRIMARY KEY,
 attempt_id TEXT NOT NULL REFERENCES attempt(attempt_id),
 revision_id TEXT NOT NULL,
 destination TEXT NOT NULL,
 mode TEXT NOT NULL CHECK(mode IN ('automatic','deliberate','control')),
 kind TEXT NOT NULL CHECK(kind IN ('entry','expansion','retry','evidence','notice')),
 tokens INTEGER NOT NULL CHECK(tokens>=0), tokenizer TEXT NOT NULL, delivered_at TEXT NOT NULL
);
INSERT INTO card_delivery_v5 SELECT * FROM card_delivery;
DROP TABLE card_delivery;
ALTER TABLE card_delivery_v5 RENAME TO card_delivery;
CREATE UNIQUE INDEX card_delivery_no_repeat ON card_delivery(attempt_id,revision_id,destination)
 WHERE mode='automatic' AND kind='entry';
CREATE INDEX card_delivery_attempt ON card_delivery(attempt_id,mode);
CREATE TRIGGER card_delivery_immutable BEFORE UPDATE ON card_delivery
BEGIN SELECT RAISE(ABORT,'delivery log is immutable'); END;
CREATE TRIGGER card_delivery_known_revision BEFORE INSERT ON card_delivery
WHEN NOT EXISTS (SELECT 1 FROM card_revision WHERE revision_id=NEW.revision_id)
 AND NOT (NEW.mode='control' AND NEW.kind='notice' AND EXISTS
  (SELECT 1 FROM card_delivery WHERE attempt_id=NEW.attempt_id AND revision_id=NEW.revision_id
   AND destination=NEW.destination AND mode='automatic' AND kind='entry'))
BEGIN SELECT RAISE(ABORT,'delivery needs a live revision or a prior delivery receipt'); END;
CREATE TABLE card_conflict_purge (
 conflict_id TEXT PRIMARY KEY REFERENCES card_conflict(conflict_id),
 state TEXT NOT NULL CHECK(state IN ('needs_review','dissolved','reviewed'))
);

-- Digest is recorded with the worker's accepted output; v4 drafts have no digest
-- and remain inspectable but cannot be materialized.
CREATE TABLE distill_draft_projection (
 job_id TEXT PRIMARY KEY REFERENCES distill_draft(job_id) ON DELETE CASCADE,
 sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*')
);
-- Durable, payload-free deletion/idempotency receipts. No card/revision FK:
-- suppression purges those rows but must not permit re-materializing the job.
-- Job admission fields are already immutable in v4; they remain the authority.
CREATE TABLE distill_card_origin (
 job_id TEXT PRIMARY KEY REFERENCES hosted_job(job_id),
 card_id TEXT NOT NULL UNIQUE,
 revision_id TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL
);
CREATE TRIGGER distill_projection_immutable BEFORE UPDATE ON distill_draft_projection
BEGIN SELECT RAISE(ABORT,'staged projection is immutable'); END;
CREATE TRIGGER distill_staged_body_immutable BEFORE UPDATE ON distill_draft
BEGIN SELECT RAISE(ABORT,'staged proposal is immutable'); END;
CREATE TRIGGER distill_card_no_reuse BEFORE INSERT ON card
WHEN EXISTS (SELECT 1 FROM distill_card_origin WHERE card_id=NEW.card_id)
BEGIN SELECT RAISE(ABORT,'purged card identity cannot be reused'); END;
CREATE TRIGGER distill_origin_valid BEFORE INSERT ON distill_card_origin
WHEN NOT EXISTS (
 SELECT 1 FROM hosted_job j
 JOIN distill_draft d ON d.job_id=j.job_id
 JOIN distill_draft_projection p ON p.job_id=j.job_id
 JOIN consent_generation g ON g.provider=j.provider AND g.generation=j.consent_generation
 JOIN distill_source_generation s ON s.session_id=j.source_session_id
 JOIN session se ON se.session_id=j.source_session_id
 JOIN task t ON t.task_id=se.task_id
 JOIN card c ON c.card_id=NEW.card_id AND c.repo_id=t.repo_id
 JOIN card_revision r ON r.revision_id=NEW.revision_id AND r.card_id=c.card_id
 WHERE j.job_id=NEW.job_id AND j.state='done' AND g.withdrawn_at IS NULL
 AND EXISTS (SELECT 1 FROM dispatch_attempt a WHERE a.job_id=j.job_id AND a.outcome='accepted')
 AND s.suppressed=0 AND s.generation=j.source_deletion_generation
 AND r.revision_no=1 AND r.source='distilled' AND r.state='draft'
 AND r.task_id=se.task_id AND r.source_observation_id IS NULL
)
BEGIN SELECT RAISE(ABORT,'invalid distilled card origin'); END;
CREATE TRIGGER distill_origin_immutable BEFORE UPDATE ON distill_card_origin
BEGIN SELECT RAISE(ABORT,'distilled card origin is immutable'); END;
CREATE TRIGGER distill_origin_retained BEFORE DELETE ON distill_card_origin
BEGIN SELECT RAISE(ABORT,'distilled card receipt must be retained'); END;
CREATE TRIGGER distilled_revision_is_draft BEFORE INSERT ON card_revision
WHEN NEW.source='distilled' AND NEW.state!='draft'
BEGIN SELECT RAISE(ABORT,'distilled revisions stay drafts'); END;

-- All P5 discard routes (withdrawal, source suppression, TTL purge) converge here.
-- Do not weaken to ordinary quarantine: it is liftable and retains model text.
CREATE TRIGGER distill_card_purge AFTER UPDATE OF state ON hosted_job
WHEN NEW.state='discarded'
BEGIN
 DELETE FROM distill_draft WHERE job_id=NEW.job_id;
 UPDATE hosted_job SET payload=X'' WHERE job_id=NEW.job_id;
 DELETE FROM card_text WHERE revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 -- Keep other members blocked by an unresolved, redacted conflict. Removing the
 -- whole conflict could silently enable reuse of a contradictory surviving card.
 INSERT OR REPLACE INTO card_conflict_purge
 SELECT DISTINCT affected.conflict_id,CASE WHEN
  (SELECT COUNT(*) FROM card_conflict_member m WHERE m.conflict_id=affected.conflict_id
   AND m.revision_id NOT IN (SELECT revision_id FROM card_revision WHERE card_id IN
    (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id)))<=1
  THEN 'dissolved' ELSE 'needs_review' END
 FROM card_conflict_member affected WHERE affected.revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 UPDATE card_conflict SET scope='[source suppressed]' WHERE conflict_id IN
  (SELECT conflict_id FROM card_conflict_member WHERE revision_id IN
   (SELECT revision_id FROM card_revision WHERE card_id IN
    (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id)));
 DELETE FROM card_conflict_resolution WHERE chosen_revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id))
  OR conflict_id IN (SELECT conflict_id FROM card_conflict_member WHERE revision_id IN
   (SELECT revision_id FROM card_revision WHERE card_id IN
    (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id)));
 DELETE FROM card_conflict_member WHERE revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 DELETE FROM card_approval WHERE revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 DELETE FROM applicability_check WHERE revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 DELETE FROM card_quarantine WHERE card_id IN
  (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id);
 DELETE FROM anchor WHERE revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 DELETE FROM assumption WHERE revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 DELETE FROM evidence WHERE revision_id IN
  (SELECT revision_id FROM card_revision WHERE card_id IN
   (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id));
 DELETE FROM card_revision WHERE card_id IN
  (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id);
 DELETE FROM card WHERE card_id IN
  (SELECT card_id FROM distill_card_origin WHERE job_id=NEW.job_id);
END;
CREATE TRIGGER distill_consent_discard AFTER UPDATE OF withdrawn_at ON consent_generation
WHEN NEW.withdrawn_at IS NOT NULL
BEGIN
 DELETE FROM distill_draft WHERE job_id IN
  (SELECT job_id FROM hosted_job WHERE provider=NEW.provider AND consent_generation=NEW.generation);
 UPDATE hosted_job SET state='discarded',payload=X''
  WHERE provider=NEW.provider AND consent_generation=NEW.generation;
END;
CREATE TRIGGER distill_source_discard AFTER UPDATE OF generation,suppressed ON distill_source_generation
WHEN NEW.suppressed=1 OR NEW.generation!=OLD.generation
BEGIN
 DELETE FROM distill_draft WHERE job_id IN
  (SELECT job_id FROM hosted_job WHERE source_session_id=NEW.session_id);
 UPDATE hosted_job SET state='discarded',payload=X'' WHERE source_session_id=NEW.session_id;
END;

CREATE TRIGGER distill_conflict_reviewed AFTER INSERT ON card_conflict_resolution
BEGIN
 UPDATE card_conflict_purge SET state='reviewed' WHERE conflict_id=NEW.conflict_id;
END;
CREATE TRIGGER distill_revision_no_reuse BEFORE INSERT ON card_revision
WHEN EXISTS (SELECT 1 FROM card_delivery WHERE revision_id=NEW.revision_id)
 OR EXISTS (SELECT 1 FROM distill_card_origin WHERE revision_id=NEW.revision_id)
BEGIN SELECT RAISE(ABORT,'historical revision identity cannot be reused'); END;
