ALTER TABLE sources ADD COLUMN start_after_message_id bigint CHECK (start_after_message_id >= 0);
ALTER TABLE sources ADD COLUMN start_after_at timestamptz;
