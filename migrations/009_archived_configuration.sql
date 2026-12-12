ALTER TABLE accounts ADD COLUMN archived_at timestamptz;
ALTER TABLE sources ADD COLUMN archived_at timestamptz;
