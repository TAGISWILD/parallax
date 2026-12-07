CREATE TABLE sync_intent (
  scope TEXT NOT NULL,
  operation_id TEXT NOT NULL,
  repo_id TEXT NOT NULL,
  object_id TEXT NOT NULL,
  action TEXT NOT NULL,
  revision_id TEXT,
  state TEXT NOT NULL CHECK (state IN ('pending', 'applied', 'review')),
  result TEXT,
  object_version INTEGER,
  PRIMARY KEY (scope, operation_id)
);

CREATE INDEX sync_intent_object ON sync_intent (repo_id, object_id, action, state);
