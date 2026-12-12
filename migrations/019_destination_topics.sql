ALTER TABLE deliveries ADD COLUMN destination_thread_id bigint CHECK (destination_thread_id > 0);
ALTER TABLE edit_jobs ADD COLUMN planned_destination_thread_id bigint CHECK (planned_destination_thread_id > 0);
