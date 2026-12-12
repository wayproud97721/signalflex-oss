CREATE TABLE pilotx_export_identities (
    source_id bigint NOT NULL REFERENCES sources(id),
    telegram_message_id bigint NOT NULL,
    wire_message_id text NOT NULL UNIQUE,
    PRIMARY KEY(source_id,telegram_message_id)
);
-- Preserve the wire identities already acknowledged before this migration.
INSERT INTO pilotx_export_identities(source_id,telegram_message_id,wire_message_id)
SELECT DISTINCT m.source_id,m.telegram_message_id,'sf-message-' || m.id::text
FROM messages m JOIN pilotx_export_receipts p ON p.message_id=m.id;
CREATE TABLE pilotx_ai_export_receipts (
    job_id bigint PRIMARY KEY REFERENCES ai_jobs(id) ON DELETE CASCADE,
    accepted_at timestamptz NOT NULL DEFAULT now()
);
