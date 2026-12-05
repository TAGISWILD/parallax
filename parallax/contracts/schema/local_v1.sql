-- Parallax local schema v1 (01-contracts §5, decision D5).
-- Connection settings (journal_mode=WAL, foreign_keys=ON, busy_timeout) are set by the
-- store at connect time, not here. Later numbered files are applied by P1 migrations.

CREATE TABLE schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);  -- contract_version, store_id, created_at

CREATE TABLE repo_registration (
  repo_id        TEXT PRIMARY KEY,
  store_id       TEXT NOT NULL,
  git_common_dir TEXT NOT NULL UNIQUE,
  display_name   TEXT NOT NULL,
  team_repo_id   TEXT,
  registered_at  TEXT NOT NULL
);

CREATE TABLE worktree (
  worktree_id    TEXT PRIMARY KEY,
  repo_id        TEXT NOT NULL REFERENCES repo_registration(repo_id),
  last_seen_path TEXT NOT NULL,
  shared_mode    INTEGER NOT NULL DEFAULT 0 CHECK (shared_mode IN (0, 1)),
  registered_at  TEXT NOT NULL
);

CREATE TABLE task (
  task_id               TEXT PRIMARY KEY,
  repo_id               TEXT NOT NULL REFERENCES repo_registration(repo_id),
  initial_goal          TEXT NOT NULL,
  state                 TEXT NOT NULL CHECK (state IN ('active','interrupted','completed','abandoned')),
  holder_generation     INTEGER NOT NULL DEFAULT 0,
  holder_session_id     TEXT,
  current_checkpoint_id TEXT,
  parent_task_id        TEXT REFERENCES task(task_id),
  created_at            TEXT NOT NULL
);

CREATE TABLE request_update (
  task_id     TEXT NOT NULL REFERENCES task(task_id),
  seq         INTEGER NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('initial','amendment','replacement','ambiguous')),
  text        TEXT,
  text_digest TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  PRIMARY KEY (task_id, seq)
);

CREATE TABLE attempt (
  attempt_id TEXT PRIMARY KEY,
  task_id    TEXT NOT NULL REFERENCES task(task_id),
  seq        INTEGER NOT NULL,
  reason     TEXT NOT NULL CHECK (reason IN ('initial','explicit_new','replacement')),
  started_at TEXT NOT NULL,
  UNIQUE (task_id, seq)
);

CREATE TABLE session (
  session_id          TEXT PRIMARY KEY,
  task_id             TEXT NOT NULL REFERENCES task(task_id),
  attempt_id          TEXT NOT NULL REFERENCES attempt(attempt_id),
  adapter             TEXT NOT NULL,
  adapter_version     TEXT NOT NULL,
  adapter_session_ref TEXT,
  worktree_id         TEXT NOT NULL REFERENCES worktree(worktree_id),
  observed_branch     TEXT,
  observed_head       TEXT,
  started_at          TEXT NOT NULL,
  ended_at            TEXT
);
CREATE UNIQUE INDEX session_adapter_ref ON session(adapter, adapter_session_ref)
  WHERE adapter_session_ref IS NOT NULL;

CREATE TABLE captured_event (
  session_id      TEXT NOT NULL REFERENCES session(session_id),
  local_seq       INTEGER NOT NULL,
  kind            TEXT NOT NULL,
  source_event_id TEXT,
  source_offset   INTEGER,
  observed_at     TEXT NOT NULL,
  fields_json     TEXT NOT NULL,
  PRIMARY KEY (session_id, local_seq)
);
CREATE UNIQUE INDEX captured_event_src_id  ON captured_event(session_id, source_event_id) WHERE source_event_id IS NOT NULL;
CREATE UNIQUE INDEX captured_event_src_off ON captured_event(session_id, source_offset)   WHERE source_offset IS NOT NULL;

CREATE TABLE session_capture_state (
  session_id         TEXT PRIMARY KEY REFERENCES session(session_id),
  coverage           TEXT NOT NULL CHECK (coverage IN ('contiguous','known_loss','unknown')),
  last_source_ref    TEXT,
  last_event_at      TEXT,
  last_checkpoint_at TEXT
);

CREATE TABLE capture_gap (
  gap_id      TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL REFERENCES session(session_id),
  from_ref    TEXT,
  to_ref      TEXT,
  reason      TEXT NOT NULL,
  recorded_at TEXT NOT NULL
);

CREATE TABLE worktree_observation (
  observation_id      TEXT PRIMARY KEY,
  worktree_id         TEXT NOT NULL REFERENCES worktree(worktree_id),
  started_at          TEXT NOT NULL,
  ended_at            TEXT NOT NULL,
  head_start          TEXT,
  head_end            TEXT,
  index_fingerprint   TEXT,
  working_fingerprint TEXT,
  stability           TEXT NOT NULL CHECK (stability IN ('stable','unstable','partial','unavailable')),
  omitted_count       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE observed_entry (
  observation_id TEXT NOT NULL REFERENCES worktree_observation(observation_id),
  entry_no       INTEGER NOT NULL,
  path           TEXT,
  path_token     TEXT,
  area           TEXT NOT NULL CHECK (area IN ('staged','unstaged','untracked')),
  status         TEXT NOT NULL CHECK (status IN ('included','excluded','unreadable','missing','oversized','unstable','unsupported')),
  digest         TEXT,
  size           INTEGER,
  PRIMARY KEY (observation_id, entry_no),
  CHECK (path IS NOT NULL OR path_token IS NOT NULL)
);

CREATE TABLE checkpoint (
  checkpoint_id    TEXT PRIMARY KEY,
  session_id       TEXT NOT NULL REFERENCES session(session_id),
  seq              INTEGER NOT NULL,
  source_first     TEXT,
  source_last      TEXT,
  request_seq      INTEGER NOT NULL,
  plan_json        TEXT,
  actions_json     TEXT NOT NULL,
  coverage         TEXT NOT NULL CHECK (coverage IN ('contiguous','known_loss','unknown')),
  observation_id   TEXT REFERENCES worktree_observation(observation_id),
  committed_at     TEXT NOT NULL,
  UNIQUE (session_id, seq)
);
CREATE TRIGGER checkpoint_immutable BEFORE UPDATE ON checkpoint
BEGIN SELECT RAISE(ABORT, 'checkpoint is immutable'); END;
CREATE TRIGGER observation_immutable BEFORE UPDATE ON worktree_observation
BEGIN SELECT RAISE(ABORT, 'observation is immutable'); END;

CREATE TABLE handoff (
  handoff_id             TEXT PRIMARY KEY,
  task_id                TEXT NOT NULL REFERENCES task(task_id),
  source_session_id      TEXT NOT NULL REFERENCES session(session_id),
  selected_checkpoint_id TEXT NOT NULL REFERENCES checkpoint(checkpoint_id),
  expected_source_tip    TEXT NOT NULL,
  expected_generation    INTEGER NOT NULL,
  successor_session_id   TEXT NOT NULL REFERENCES session(session_id),
  resulting_generation   INTEGER NOT NULL,
  committed_at           TEXT NOT NULL,
  UNIQUE (task_id, resulting_generation)
);
