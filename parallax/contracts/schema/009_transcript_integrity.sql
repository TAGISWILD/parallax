-- Existing v8 links remain unverified and cannot capture more data automatically.
-- Only a new task/session can establish a trustworthy boundary.
ALTER TABLE transcript_source ADD COLUMN file_identity TEXT;
ALTER TABLE transcript_source ADD COLUMN prefix_bytes INTEGER;
ALTER TABLE transcript_source ADD COLUMN prefix_sha256 TEXT;
