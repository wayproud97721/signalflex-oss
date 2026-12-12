ALTER TABLE messages ADD COLUMN revision integer NOT NULL DEFAULT 1;
ALTER TABLE messages ADD COLUMN content_hash text;
ALTER TABLE messages ADD COLUMN source_edited_at timestamptz;
ALTER TABLE deliveries ADD COLUMN sender_type text NOT NULL DEFAULT 'legacy_unknown';
ALTER TABLE deliveries ADD COLUMN sender_id bigint;
ALTER TABLE deliveries ADD COLUMN synced_revision integer NOT NULL DEFAULT 0;
ALTER TABLE deliveries ADD COLUMN last_synced_at timestamptz;
ALTER TABLE deliveries ADD COLUMN edit_count integer NOT NULL DEFAULT 0;
ALTER TABLE deliveries ADD COLUMN edit_status text NOT NULL DEFAULT 'none';
CREATE TABLE message_revisions (
 message_id bigint REFERENCES messages(id), revision integer NOT NULL,
 text text NOT NULL, entities_json jsonb NOT NULL, media_reference text,
 content_hash text NOT NULL, source_edited_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(message_id,revision)
);
CREATE TABLE edit_jobs (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 delivery_id bigint NOT NULL REFERENCES deliveries(id), message_id bigint NOT NULL REFERENCES messages(id),
 revision integer NOT NULL, status text NOT NULL DEFAULT 'pending'
 CHECK(status IN ('pending','sending','synced','failed','uncertain','superseded')),
 attempt_count integer NOT NULL DEFAULT 0,next_attempt_at timestamptz NOT NULL DEFAULT now(),
 claimed_at timestamptz,synced_at timestamptz,last_error text,
 UNIQUE(delivery_id,revision),FOREIGN KEY(message_id,revision) REFERENCES message_revisions(message_id,revision)
);
CREATE INDEX edit_jobs_due ON edit_jobs(next_attempt_at,id) WHERE status='pending';
CREATE INDEX messages_edit_window ON messages(source_id,posted_at,id);
ALTER TABLE edit_jobs ADD COLUMN correction_reason text;
ALTER TABLE edit_jobs ADD COLUMN destination_message_ids bigint[];
ALTER TABLE deliveries ADD COLUMN original_sender_type text;
ALTER TABLE deliveries ADD COLUMN original_sender_id bigint;
ALTER TABLE deliveries ADD COLUMN original_destination_message_ids bigint[];
ALTER TABLE edit_jobs DROP CONSTRAINT edit_jobs_status_check;
ALTER TABLE edit_jobs ADD CONSTRAINT edit_jobs_status_check CHECK(status IN ('pending','sending','synced','failed','uncertain','superseded','incomplete'));
CREATE OR REPLACE FUNCTION classify_alert_severity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 NEW.severity := CASE WHEN NEW.kind IN ('collector_error','source_recovery_error','heartbeat_failed','delivery_failed','delivery_uncertain','delivery_incomplete','bot_unavailable','edit_failed','edit_incomplete','edit_uncertain') THEN 'critical'
 WHEN NEW.kind='delivery_backlog' THEN 'warning' ELSE 'info' END;
 RETURN NEW;
END $$;
