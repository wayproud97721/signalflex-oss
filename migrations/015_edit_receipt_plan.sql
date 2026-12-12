ALTER TABLE edit_jobs ADD COLUMN IF NOT EXISTS expected_message_count integer CHECK (expected_message_count BETWEEN 1 AND 100);
ALTER TABLE edit_jobs ADD COLUMN IF NOT EXISTS planned_sender_id bigint CHECK (planned_sender_id > 0);
ALTER TABLE edit_jobs ADD COLUMN IF NOT EXISTS planned_destination_peer_id bigint CHECK (planned_destination_peer_id < 0);
ALTER TABLE edit_jobs ADD COLUMN IF NOT EXISTS operation text CHECK (operation IN ('edit','correction'));
