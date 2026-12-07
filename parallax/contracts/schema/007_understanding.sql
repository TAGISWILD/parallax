-- PROPOSED contract v7 (roadmap v6 · R1): requires the three owners' approval before
-- merge. Additive only: no existing table, column or trigger changes, so rollback is
-- "stop using a v7 client" (a v5 client refuses to write a v7 store, v5 §9).
--
-- Agent-authored task understanding, one linear chain per task. Each revision is
-- committed with a payload-free carrier checkpoint in the same transaction, so the
-- existing takeover is the only ownership mechanism.
CREATE TABLE understanding_revision (
  understanding_id            TEXT PRIMARY KEY,
  task_id                     TEXT NOT NULL REFERENCES task(task_id),
  revision_no                 INTEGER NOT NULL CHECK (revision_no >= 1),
  parent_id                   TEXT REFERENCES understanding_revision(understanding_id),
  session_id                  TEXT NOT NULL REFERENCES session(session_id),
  author                      TEXT NOT NULL,
  checkpoint_id               TEXT NOT NULL UNIQUE REFERENCES checkpoint(checkpoint_id),
  request_seq                 INTEGER NOT NULL CHECK (request_seq >= 1),
  holder_generation_at_commit INTEGER NOT NULL CHECK (holder_generation_at_commit >= 0),
  worktree_id                 TEXT NOT NULL REFERENCES worktree(worktree_id),
  observed_branch             TEXT,
  observed_head               TEXT,
  content_json                TEXT,            -- NULL once withdrawn
  withheld_json               TEXT NOT NULL,   -- field paths removed by exclusion
  content_digest              TEXT NOT NULL CHECK (content_digest GLOB 'sha256:*' AND length(content_digest) = 71),
  created_at                  TEXT NOT NULL,
  withdrawn_at                TEXT,
  CHECK ((content_json IS NULL) = (withdrawn_at IS NOT NULL)),
  CHECK ((revision_no = 1) = (parent_id IS NULL)),
  UNIQUE (task_id, revision_no)
);
CREATE INDEX understanding_by_task ON understanding_revision(task_id, revision_no);

-- Revisions are immutable except for one-way withdrawal (content removed, row kept).
CREATE TRIGGER understanding_immutable BEFORE UPDATE ON understanding_revision
WHEN NOT (
  OLD.withdrawn_at IS NULL AND NEW.withdrawn_at IS NOT NULL AND NEW.content_json IS NULL
  AND NEW.understanding_id = OLD.understanding_id AND NEW.task_id = OLD.task_id
  AND NEW.revision_no = OLD.revision_no AND NEW.parent_id IS OLD.parent_id
  AND NEW.session_id = OLD.session_id AND NEW.author = OLD.author
  AND NEW.checkpoint_id = OLD.checkpoint_id AND NEW.request_seq = OLD.request_seq
  AND NEW.holder_generation_at_commit = OLD.holder_generation_at_commit
  AND NEW.worktree_id = OLD.worktree_id AND NEW.observed_branch IS OLD.observed_branch
  AND NEW.observed_head IS OLD.observed_head AND NEW.withheld_json = OLD.withheld_json
  AND NEW.content_digest = OLD.content_digest AND NEW.created_at = OLD.created_at
)
BEGIN SELECT RAISE(ABORT, 'understanding revision is immutable'); END;

CREATE TRIGGER understanding_no_delete BEFORE DELETE ON understanding_revision
BEGIN SELECT RAISE(ABORT, 'understanding revisions are withdrawn, not deleted'); END;

-- Ownership backstop: the author must be the task's holder at commit time.
CREATE TRIGGER understanding_holder_only BEFORE INSERT ON understanding_revision
WHEN NOT EXISTS (
  SELECT 1 FROM task t WHERE t.task_id = NEW.task_id
  AND t.holder_session_id = NEW.session_id
  AND t.holder_generation = NEW.holder_generation_at_commit
)
BEGIN SELECT RAISE(ABORT, 'only the current holder may record understanding'); END;
