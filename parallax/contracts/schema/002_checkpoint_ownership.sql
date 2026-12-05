-- Contract v2: run after local_v1.sql under the migration runner's exclusive lock.
-- Historical ownership cannot be reconstructed from timestamps. Leave it NULL.
-- The runner updates schema_meta.contract_version only after successful migration.
ALTER TABLE checkpoint ADD COLUMN holder_generation_at_commit INTEGER
  CHECK (holder_generation_at_commit IS NULL OR holder_generation_at_commit >= 0);
ALTER TABLE checkpoint ADD COLUMN holder_session_id_at_commit TEXT REFERENCES session(session_id)
  CHECK ((holder_generation_at_commit IS NULL) = (holder_session_id_at_commit IS NULL));

-- New rows must receive both values from the task inside the checkpoint transaction.
-- The existing checkpoint_immutable trigger continues to prohibit later edits.
