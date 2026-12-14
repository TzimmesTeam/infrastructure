BEGIN;
ALTER TABLE cp_tasks ADD COLUMN IF NOT EXISTS processed_deals BIGINT
    CHECK (processed_deals >= 0);
COMMIT;
