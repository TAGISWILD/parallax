-- Contract v6 (decision D19): working notes. Applied after 005 under the migration
-- runner's exclusive lock. Notes are redacted before they reach this table.
CREATE TABLE working_note (
  note_id        TEXT PRIMARY KEY,
  task_id        TEXT NOT NULL REFERENCES task(task_id),
  session_id     TEXT REFERENCES session(session_id),
  source         TEXT NOT NULL CHECK (source IN ('agent_last_message','explicit')),
  hook           TEXT,
  author         TEXT NOT NULL,
  text           TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 4000),
  original_chars INTEGER NOT NULL CHECK (original_chars >= 0),
  truncated      INTEGER NOT NULL CHECK (truncated IN (0, 1)),
  redactions     INTEGER NOT NULL CHECK (redactions >= 0),
  recorded_at    TEXT NOT NULL,
  CHECK ((source = 'explicit') OR (session_id IS NOT NULL AND hook IS NOT NULL))
);
CREATE INDEX working_note_task ON working_note(task_id, recorded_at);

CREATE TRIGGER working_note_immutable BEFORE UPDATE ON working_note
BEGIN SELECT RAISE(ABORT, 'working note is immutable'); END;
