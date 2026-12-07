CREATE TABLE sync_state (
  scope TEXT PRIMARY KEY,
  cursor TEXT NOT NULL,
  snapshot_watermark TEXT NOT NULL,
  access_generation TEXT NOT NULL
);

CREATE TABLE projection_cache (
  scope TEXT NOT NULL REFERENCES sync_state(scope) ON DELETE CASCADE,
  publication_id TEXT NOT NULL,
  revision_id TEXT NOT NULL,
  fields_json TEXT NOT NULL,
  PRIMARY KEY (scope, publication_id)
);

-- Pending writes survive projection invalidation and snapshot replacement.
CREATE TABLE outbox (
  scope TEXT NOT NULL,
  operation_id TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  request_json TEXT NOT NULL,
  PRIMARY KEY (scope, operation_id)
);
