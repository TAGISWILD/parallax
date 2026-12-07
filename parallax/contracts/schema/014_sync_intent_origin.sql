-- Bind cross-session recovery to the original Tandem server.
ALTER TABLE sync_intent ADD COLUMN origin TEXT;
