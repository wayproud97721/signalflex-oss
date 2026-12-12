BEGIN;
-- Auto-cleanup of non-signal chatter (greetings, lone stickers, promos) from the
-- destination group. NULL = not checked yet; 'kept' or 'deleted' afterwards.
ALTER TABLE deliveries ADD COLUMN cleanup_status text CHECK (cleanup_status IN ('kept','deleted','failed'));
CREATE INDEX deliveries_cleanup_due_idx ON deliveries(delivered_at) WHERE cleanup_status IS NULL AND status='delivered';
COMMIT;
