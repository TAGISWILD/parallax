-- DRAFT for review (P4 · S01 contracts PR). Contract v3: local decision cards.
-- Applied after local_v1.sql and 002_checkpoint_ownership.sql (PR #3, contract v2)
-- under the migration runner's exclusive lock. Behaviour: v5 §3, §5, §6.
--
-- Principles
-- * Revisions, evidence, assumptions and anchors are immutable (triggers below). Any
--   change to conclusion, evidence, assumptions or material context is a new revision.
-- * Approval, applicability and quarantine are separate append-only records keyed by
--   the exact revision, so they never carry over to a new revision.
-- * Budget spending is derived from the delivery log (never a mutable counter that
--   can drift); only the per-attempt limits are stored.

CREATE TABLE card (
  card_id    TEXT PRIMARY KEY,
  repo_id    TEXT NOT NULL REFERENCES repo_registration(repo_id),
  created_at TEXT NOT NULL
);

CREATE TABLE card_revision (
  revision_id           TEXT PRIMARY KEY,
  card_id               TEXT NOT NULL REFERENCES card(card_id),
  revision_no           INTEGER NOT NULL CHECK (revision_no >= 1),
  author                TEXT NOT NULL,
  source                TEXT NOT NULL CHECK (source IN ('explicit','distilled','human')),
  question              TEXT NOT NULL,
  conclusion            TEXT,
  state                 TEXT NOT NULL CHECK (state IN ('draft','concluded','withdrawn')),
  source_observation_id TEXT REFERENCES worktree_observation(observation_id),
  supersedes            TEXT REFERENCES card_revision(revision_id),
  task_id               TEXT REFERENCES task(task_id),
  created_at            TEXT NOT NULL,
  UNIQUE (card_id, revision_no),
  CHECK ((revision_no = 1) = (supersedes IS NULL)),
  CHECK (state <> 'concluded' OR conclusion IS NOT NULL)
);

-- Evidence keeps a stable evidence_id across revisions; rows are copied per revision.
CREATE TABLE evidence (
  revision_id     TEXT NOT NULL REFERENCES card_revision(revision_id),
  evidence_id     TEXT NOT NULL,
  position        INTEGER NOT NULL,
  claim           TEXT NOT NULL,
  source_revision TEXT NOT NULL,   -- commit or dirty-state digest
  procedure       TEXT NOT NULL,
  result          TEXT NOT NULL CHECK (result IN ('ok','failed','interrupted','not_run','unknown')),
  issuer          TEXT NOT NULL,
  environment     TEXT NOT NULL,
  expires_at      TEXT,
  PRIMARY KEY (revision_id, evidence_id),
  UNIQUE (revision_id, position)
);

-- Assumptions belong to the revision itself or to one evidence record of it.
CREATE TABLE assumption (
  revision_id   TEXT NOT NULL REFERENCES card_revision(revision_id),
  assumption_no INTEGER NOT NULL,
  evidence_id   TEXT,              -- NULL: assumption of the revision
  text          TEXT NOT NULL,
  role          TEXT NOT NULL DEFAULT 'required' CHECK (role IN ('required','informational')),
  verification  TEXT,              -- NULL: cannot be checked, so applicability is unknown
  expires_at    TEXT,
  PRIMARY KEY (revision_id, assumption_no),
  FOREIGN KEY (revision_id, evidence_id) REFERENCES evidence(revision_id, evidence_id)
);

CREATE TABLE anchor (
  revision_id    TEXT NOT NULL,
  assumption_no  INTEGER NOT NULL,
  anchor_no      INTEGER NOT NULL,
  repo_id        TEXT NOT NULL REFERENCES repo_registration(repo_id),
  path           TEXT NOT NULL,    -- root-relative
  symbol         TEXT,
  parser_version TEXT NOT NULL,
  digest         TEXT NOT NULL,
  role           TEXT NOT NULL DEFAULT 'required' CHECK (role IN ('required','informational')),
  verification   TEXT NOT NULL CHECK (verification IN ('symbol_digest','file_digest','config_key','manual')),
  observation_id TEXT NOT NULL REFERENCES worktree_observation(observation_id),
  expires_at     TEXT,
  PRIMARY KEY (revision_id, assumption_no, anchor_no),
  FOREIGN KEY (revision_id, assumption_no) REFERENCES assumption(revision_id, assumption_no)
);
CREATE INDEX anchor_path ON anchor(repo_id, path);

-- Editorial approval of an exact revision (never inherited by a later revision).
CREATE TABLE card_approval (
  approval_id TEXT PRIMARY KEY,
  revision_id TEXT NOT NULL REFERENCES card_revision(revision_id),
  approver    TEXT NOT NULL,
  approved_at TEXT NOT NULL
);

-- Append-only applicability results; the latest per revision is current.
CREATE TABLE applicability_check (
  check_id       TEXT PRIMARY KEY,
  revision_id    TEXT NOT NULL REFERENCES card_revision(revision_id),
  observation_id TEXT REFERENCES worktree_observation(observation_id),
  result         TEXT NOT NULL CHECK (result IN ('checked','changed','unknown')),
  details_json   TEXT NOT NULL,    -- per assumption/anchor outcome, no file contents
  checked_at     TEXT NOT NULL
);
CREATE INDEX applicability_latest ON applicability_check(revision_id, checked_at);

-- Quarantine and redaction suppress automatic delivery and ordinary lookup (v5 §6).
CREATE TABLE card_quarantine (
  quarantine_id TEXT PRIMARY KEY,
  card_id       TEXT NOT NULL REFERENCES card(card_id),
  revision_id   TEXT REFERENCES card_revision(revision_id),  -- NULL: whole card
  reason        TEXT NOT NULL,
  placed_at     TEXT NOT NULL,
  lifted_at     TEXT
);

-- Local conflicts (S09). A conflict set names exact revisions and a scope; a
-- resolution names the exact revisions and scope it resolves. A new contradictory
-- revision opens a new conflict that can reference the earlier one.
CREATE TABLE card_conflict (
  conflict_id TEXT PRIMARY KEY,
  repo_id     TEXT NOT NULL REFERENCES repo_registration(repo_id),
  scope       TEXT NOT NULL,
  reopens     TEXT REFERENCES card_conflict(conflict_id),
  opened_at   TEXT NOT NULL
);
CREATE TABLE card_conflict_member (
  conflict_id TEXT NOT NULL REFERENCES card_conflict(conflict_id),
  revision_id TEXT NOT NULL REFERENCES card_revision(revision_id),
  PRIMARY KEY (conflict_id, revision_id)
);
CREATE TABLE card_conflict_resolution (
  resolution_id      TEXT PRIMARY KEY,
  conflict_id        TEXT NOT NULL UNIQUE REFERENCES card_conflict(conflict_id),
  chosen_revision_id TEXT REFERENCES card_revision(revision_id),  -- NULL: none applies
  scope              TEXT NOT NULL,
  resolver           TEXT NOT NULL,
  resolved_at        TEXT NOT NULL
);

-- Per-attempt automatic budget limits, frozen when the attempt first spends (D4).
CREATE TABLE attempt_budget (
  attempt_id     TEXT PRIMARY KEY REFERENCES attempt(attempt_id),
  max_entries    INTEGER NOT NULL CHECK (max_entries >= 0),
  max_tokens     INTEGER NOT NULL CHECK (max_tokens >= 0),
  control_tokens INTEGER NOT NULL CHECK (control_tokens >= 0),
  created_at     TEXT NOT NULL
);

-- Every delivery, by exact revision and destination. Spending = SUM over this table.
CREATE TABLE card_delivery (
  delivery_id  TEXT PRIMARY KEY,
  attempt_id   TEXT NOT NULL REFERENCES attempt(attempt_id),
  revision_id  TEXT NOT NULL REFERENCES card_revision(revision_id),
  destination  TEXT NOT NULL,      -- adapter + delivery point, e.g. "claude_code:prompt"
  mode         TEXT NOT NULL CHECK (mode IN ('automatic','deliberate','control')),
  kind         TEXT NOT NULL CHECK (kind IN ('entry','expansion','retry','evidence','notice')),
  tokens       INTEGER NOT NULL CHECK (tokens >= 0),
  tokenizer    TEXT NOT NULL,      -- destination tokenizer, or 'bound' for a conservative estimate
  delivered_at TEXT NOT NULL
);
-- No repeated automatic entry of one revision to one destination within an attempt.
CREATE UNIQUE INDEX card_delivery_no_repeat ON card_delivery(attempt_id, revision_id, destination)
  WHERE mode = 'automatic' AND kind = 'entry';
CREATE INDEX card_delivery_attempt ON card_delivery(attempt_id, mode);

-- Lexical retrieval. Rows are written by the store in the same transaction as the
-- revision and its evidence (claims need the evidence rows, so no trigger).
CREATE VIRTUAL TABLE card_text USING fts5(
  revision_id UNINDEXED, question, conclusion, claims, tokenize = 'unicode61'
);

CREATE TRIGGER card_revision_immutable BEFORE UPDATE ON card_revision
BEGIN SELECT RAISE(ABORT, 'card revision is immutable'); END;
CREATE TRIGGER evidence_immutable BEFORE UPDATE ON evidence
BEGIN SELECT RAISE(ABORT, 'evidence is immutable'); END;
CREATE TRIGGER assumption_immutable BEFORE UPDATE ON assumption
BEGIN SELECT RAISE(ABORT, 'assumption is immutable'); END;
CREATE TRIGGER anchor_immutable BEFORE UPDATE ON anchor
BEGIN SELECT RAISE(ABORT, 'anchor is immutable'); END;
CREATE TRIGGER applicability_immutable BEFORE UPDATE ON applicability_check
BEGIN SELECT RAISE(ABORT, 'applicability check is immutable'); END;
CREATE TRIGGER card_delivery_immutable BEFORE UPDATE ON card_delivery
BEGIN SELECT RAISE(ABORT, 'delivery log is immutable'); END;
