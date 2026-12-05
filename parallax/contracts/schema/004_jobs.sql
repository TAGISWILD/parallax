-- PROPOSED contract v4, requires three-owner contracts review before shipping.
-- Per-user queue; no SQL transaction spans model/network I/O.
CREATE TABLE consent_generation (
 provider TEXT NOT NULL, generation INTEGER NOT NULL CHECK(generation>0),
 granted_at TEXT NOT NULL, withdrawn_at TEXT, payload_classes TEXT NOT NULL,
 PRIMARY KEY(provider,generation)
);
CREATE TABLE distill_source_generation (
 session_id TEXT PRIMARY KEY REFERENCES session(session_id),
 generation INTEGER NOT NULL DEFAULT 0 CHECK(generation>=0),
 suppressed INTEGER NOT NULL DEFAULT 0 CHECK(suppressed IN (0,1))
);
CREATE TABLE hosted_job (
 job_id TEXT PRIMARY KEY, provider TEXT NOT NULL, consent_generation INTEGER NOT NULL,
 source_session_id TEXT NOT NULL REFERENCES session(session_id),
 checkpoint_id TEXT NOT NULL REFERENCES checkpoint(checkpoint_id),
 source_deletion_generation INTEGER NOT NULL, payload BLOB NOT NULL CHECK(typeof(payload)='blob' AND length(payload)<=8192),
 created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('queued','dispatching','retry','done','discarded','failed')),
 attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 2),
 FOREIGN KEY(provider,consent_generation) REFERENCES consent_generation(provider,generation),
 UNIQUE(provider,checkpoint_id)
);
CREATE TABLE distill_cursor (
 provider TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES session(session_id),
 checkpoint_seq INTEGER NOT NULL CHECK(checkpoint_seq>=0), PRIMARY KEY(provider,session_id)
);
CREATE TABLE job_loss_marker (
 marker_id TEXT PRIMARY KEY, provider TEXT NOT NULL, source_session_id TEXT NOT NULL,
 checkpoint_seq INTEGER NOT NULL,
 reason TEXT NOT NULL CHECK(reason IN ('no_consent','source_suppressed','capture_time_unavailable','expired_at_admission','queue_full','minimisation_failed')),
 recorded_at TEXT NOT NULL
);
CREATE TABLE dispatch_attempt (
 attempt_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES hosted_job(job_id),
 started_at TEXT NOT NULL, finished_at TEXT,
 outcome TEXT NOT NULL CHECK(outcome IN ('initiated','ambiguous','failed','accepted','suppressed')),
 request_bytes INTEGER NOT NULL, response_bytes INTEGER NOT NULL DEFAULT 0,
 duplicate_cost_possible INTEGER NOT NULL CHECK(duplicate_cost_possible IN (0,1))
);
-- Quarantined proposals, not reusable CardStore revisions. Atomic CardStore
-- materialisation/deletion linkage is a separately reviewed integration requirement.
CREATE TABLE distill_draft (
 job_id TEXT PRIMARY KEY REFERENCES hosted_job(job_id),
 body BLOB NOT NULL CHECK(typeof(body)='blob' AND length(body)<=8192), created_at TEXT NOT NULL
);
CREATE INDEX distill_pending ON hosted_job(state,expires_at);

CREATE UNIQUE INDEX distill_one_active_consent ON consent_generation(provider) WHERE withdrawn_at IS NULL;
CREATE TRIGGER distill_checkpoint_session BEFORE INSERT ON hosted_job
WHEN NOT EXISTS (SELECT 1 FROM checkpoint WHERE checkpoint_id=NEW.checkpoint_id AND session_id=NEW.source_session_id)
BEGIN SELECT RAISE(ABORT, 'checkpoint belongs to a different source session'); END;
-- Source identity, deletion fence and provider consent belong to the original admission.
-- Lifecycle updates may clear payloads/change state but cannot reassign evidence.
CREATE TRIGGER distill_source_immutable BEFORE UPDATE OF source_session_id,checkpoint_id,source_deletion_generation,provider,consent_generation ON hosted_job
WHEN NEW.source_session_id IS NOT OLD.source_session_id
  OR NEW.checkpoint_id IS NOT OLD.checkpoint_id
  OR NEW.source_deletion_generation IS NOT OLD.source_deletion_generation
  OR NEW.provider IS NOT OLD.provider
  OR NEW.consent_generation IS NOT OLD.consent_generation
BEGIN SELECT RAISE(ABORT, 'distillation job admission binding is immutable'); END;
