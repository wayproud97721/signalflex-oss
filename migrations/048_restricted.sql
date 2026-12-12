-- No text, images or user identifiers in the drop counters.
CREATE TABLE ai_source_drops (
    source_id bigint NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    telegram_message_id bigint NOT NULL,
    reason text NOT NULL CHECK (reason IN ('member_chat', 'member_media', 'classified_chat')),
    dropped_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source_id, telegram_message_id)
);
ALTER TABLE ai_source_checkpoints ADD COLUMN last_polled_at timestamptz;
ALTER TABLE ai_jobs ADD COLUMN sender_trusted boolean NOT NULL DEFAULT false;
-- Preserve the restriction if a saved source replay outlives the source row.
UPDATE ai_jobs SET origin='restricted_source' WHERE origin='owner_upload'
    AND (source_id IS NOT NULL OR cardinality(source_message_ids)>0 OR telegram_message_id IS NOT NULL);
