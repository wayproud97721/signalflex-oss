-- Private AI analysis of copy-restricted sources the owner's own collector account
-- is a member of. Opt-in per source (default off). Only an AI-written analysis is
-- posted to the owner's private destination group; the provider's text and images
-- are never reposted. Raw inputs are cleared shortly after processing.
ALTER TABLE sources ADD COLUMN ai_analysis boolean NOT NULL DEFAULT false;

CREATE TABLE ai_source_checkpoints (
    source_id bigint PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    last_message_id bigint NOT NULL DEFAULT 0,
    updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE ai_jobs DROP CONSTRAINT ai_jobs_origin_check;
ALTER TABLE ai_jobs ADD CONSTRAINT ai_jobs_origin_check CHECK (origin IN ('owner_upload','restricted_source'));
ALTER TABLE ai_jobs DROP CONSTRAINT ai_jobs_output_kind_check;
ALTER TABLE ai_jobs ADD CONSTRAINT ai_jobs_output_kind_check CHECK (output_kind IN ('text','original_image','reconstructed_chart','analysis'));
ALTER TABLE ai_jobs DROP CONSTRAINT ai_jobs_method_check;
ALTER TABLE ai_jobs ADD CONSTRAINT ai_jobs_method_check CHECK (method IN ('rule_parser','ai','ai_double_check','ai_analysis'));
ALTER TABLE ai_jobs ADD COLUMN source_id bigint REFERENCES sources(id) ON DELETE SET NULL;
ALTER TABLE ai_jobs ADD COLUMN telegram_message_id bigint;
ALTER TABLE ai_jobs ADD COLUMN posted_at timestamptz;
-- The raw input is erased after processing, so input_text/image may both be NULL then.
ALTER TABLE ai_jobs DROP CONSTRAINT ai_jobs_check;
ALTER TABLE ai_jobs ADD CONSTRAINT ai_jobs_input_present CHECK (input_text IS NOT NULL OR image IS NOT NULL OR origin='restricted_source');
CREATE UNIQUE INDEX ai_jobs_source_message_once ON ai_jobs(source_id, telegram_message_id) WHERE source_id IS NOT NULL;

CREATE OR REPLACE FUNCTION classify_alert_severity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 NEW.severity := CASE
 WHEN NEW.kind IN ('collector_error','source_recovery_error','heartbeat_failed','delivery_failed','delivery_uncertain','delivery_incomplete','media_incomplete','bot_unavailable','edit_failed','edit_incomplete','edit_uncertain','runtime_failure','backup_failed','database_unreachable','ai_processing_failed','ai_delivery_uncertain','ai_source_error') THEN 'critical'
 WHEN NEW.kind IN ('delivery_backlog','edit_backlog','delivery_slow','ai_quota_exhausted','ai_review_needed') THEN 'warning'
 ELSE 'info' END;
 RETURN NEW;
END $$;
