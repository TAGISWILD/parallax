-- Only local metadata. The ticket envelope must survive upgrades unchanged.
ALTER TABLE outbox ADD COLUMN card_id TEXT;
ALTER TABLE outbox ADD COLUMN attempted INTEGER NOT NULL DEFAULT 0 CHECK (attempted IN (0, 1));

-- An earlier client did not record a send attempt before making its request.
UPDATE outbox SET attempted = 1
WHERE EXISTS (
    SELECT 1 FROM sync_intent AS intent
    WHERE intent.scope = outbox.scope AND intent.operation_id = outbox.operation_id
      AND intent.action = 'submit'
);
