-- Historical capture identity is unknown; never infer it from current mappings.
ALTER TABLE messages ADD COLUMN captured_by_account_id bigint REFERENCES accounts(id) ON DELETE SET NULL;
CREATE INDEX messages_capture_account_posted_idx ON messages(captured_by_account_id,posted_at);
CREATE INDEX messages_posted_idx ON messages(posted_at);
