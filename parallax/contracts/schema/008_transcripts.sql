-- PROPOSED contract v8 (roadmap v6 step 2): requires the three owners' approval.
-- Additive only. Kept separate from 007 because stores already migrated to v7 must
-- receive these tables through their own migration step.
-- Captured app session logs (PROPOSED, roadmap v6 step 2). Only the log linked to
-- one Parallax session is read, only with the person's consent, and only after the
-- capture exclusions have been applied. Rows may be deleted (withdrawal/retention).
CREATE TABLE transcript_source (
  session_id  TEXT PRIMARY KEY REFERENCES session(session_id),
  path        TEXT NOT NULL,
  format      TEXT NOT NULL CHECK (format IN ('claude_code', 'codex')),
  start_line  INTEGER NOT NULL CHECK (start_line >= 0),
  next_line   INTEGER NOT NULL CHECK (next_line >= start_line),
  linked_at   TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE TABLE transcript_entry (
  session_id  TEXT NOT NULL REFERENCES session(session_id),
  line        INTEGER NOT NULL CHECK (line >= 0),
  part        INTEGER NOT NULL CHECK (part >= 0),
  at          TEXT,
  kind        TEXT NOT NULL CHECK (kind IN
                ('user', 'assistant', 'thinking', 'reasoning_summary', 'tool_call', 'tool_result')),
  tool        TEXT,
  text        TEXT NOT NULL,
  truncated   INTEGER NOT NULL CHECK (truncated IN (0, 1)),
  withheld    INTEGER NOT NULL CHECK (withheld IN (0, 1)),
  captured_at TEXT NOT NULL,
  PRIMARY KEY (session_id, line, part)
);
CREATE INDEX transcript_entry_by_time ON transcript_entry(session_id, at);
