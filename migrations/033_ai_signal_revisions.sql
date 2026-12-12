-- Preserve every captured source revision and each confirmed delivery stage.
-- Existing jobs and receipts remain in place; old original-stage state is not
-- inferred from a possibly incomplete legacy combined delivery.
ALTER TABLE ai_jobs ADD COLUMN standardized_output boolean NOT NULL DEFAULT false;
ALTER TABLE ai_jobs ADD COLUMN standardized_free_only boolean NOT NULL DEFAULT true;
ALTER TABLE ai_jobs ADD COLUMN standardized_connection_id bigint REFERENCES ai_connections(id) ON DELETE SET NULL;
ALTER TABLE ai_jobs ADD COLUMN source_message_ids bigint[] NOT NULL DEFAULT '{}';
ALTER TABLE ai_jobs ADD COLUMN revision integer NOT NULL DEFAULT 1 CHECK (revision > 0);
ALTER TABLE ai_jobs ADD COLUMN root_job_id bigint REFERENCES ai_jobs(id) ON DELETE SET NULL;
ALTER TABLE ai_jobs ADD COLUMN parent_job_id bigint REFERENCES ai_jobs(id) ON DELETE SET NULL;
ALTER TABLE ai_jobs ADD COLUMN content_sha256 text;
ALTER TABLE ai_jobs ADD COLUMN source_edited_at timestamptz;
ALTER TABLE ai_jobs ADD COLUMN signal_data jsonb CHECK (signal_data IS NULL OR jsonb_typeof(signal_data)='object');
ALTER TABLE ai_jobs ADD COLUMN processing_started_at timestamptz;
ALTER TABLE ai_jobs ADD COLUMN processing_completed_at timestamptz;
ALTER TABLE ai_jobs ADD COLUMN original_status text NOT NULL DEFAULT 'pending'
    CHECK (original_status IN ('pending','sending','delivered','uncertain','failed'));
ALTER TABLE ai_jobs ADD COLUMN original_message_ids bigint[] NOT NULL DEFAULT '{}';
ALTER TABLE ai_jobs ADD COLUMN original_peer_id bigint;
ALTER TABLE ai_jobs ADD COLUMN original_thread_id bigint;
ALTER TABLE ai_jobs ADD COLUMN original_delivered_at timestamptz;
ALTER TABLE ai_jobs ADD COLUMN original_last_error text;
UPDATE ai_jobs SET root_job_id=id WHERE root_job_id IS NULL;

DROP INDEX ai_jobs_source_message_once;
CREATE UNIQUE INDEX ai_jobs_source_message_revision
    ON ai_jobs(source_id, telegram_message_id, revision) WHERE source_id IS NOT NULL;
CREATE INDEX ai_jobs_root_revision ON ai_jobs(root_job_id, revision);
-- Long structured summaries are split into Telegram-sized parts by delivery.
ALTER TABLE ai_jobs DROP CONSTRAINT ai_jobs_output_text_check;
