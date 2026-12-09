-- Contract v15: where a working note stands relative to its session's checkpoints.
-- Recorded inside the note's own write transaction, the way checkpoints record
-- ownership (v2): the session's latest checkpoint at that moment, and the task's holder.
-- A note written earlier cannot be placed from timestamps. Leave its columns NULL.
ALTER TABLE working_note ADD COLUMN checkpoint_id TEXT REFERENCES checkpoint(checkpoint_id);
ALTER TABLE working_note ADD COLUMN holder_generation_at_commit INTEGER
  CHECK (holder_generation_at_commit IS NULL OR holder_generation_at_commit >= 0);
ALTER TABLE working_note ADD COLUMN holder_session_id_at_commit TEXT REFERENCES session(session_id)
  CHECK ((holder_generation_at_commit IS NULL) = (holder_session_id_at_commit IS NULL));
