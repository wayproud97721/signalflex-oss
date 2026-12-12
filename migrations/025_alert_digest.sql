-- Alert severity for new kinds (database outage, excessive delivery delay, AI engine).
CREATE OR REPLACE FUNCTION classify_alert_severity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 NEW.severity := CASE
 WHEN NEW.kind IN ('collector_error','source_recovery_error','heartbeat_failed','delivery_failed','delivery_uncertain','delivery_incomplete','media_incomplete','bot_unavailable','edit_failed','edit_incomplete','edit_uncertain','runtime_failure','backup_failed','database_unreachable','ai_processing_failed','ai_delivery_uncertain') THEN 'critical'
 WHEN NEW.kind IN ('delivery_backlog','edit_backlog','delivery_slow','ai_quota_exhausted','ai_review_needed') THEN 'warning'
 ELSE 'info' END;
 RETURN NEW;
END $$;
UPDATE alerts SET kind=kind WHERE kind IN ('database_unreachable','delivery_slow','ai_processing_failed','ai_delivery_uncertain','ai_quota_exhausted','ai_review_needed');
CREATE INDEX IF NOT EXISTS alerts_open_kind ON alerts(kind) WHERE resolved_at IS NULL;
CREATE INDEX IF NOT EXISTS deliveries_delivered_at ON deliveries(delivered_at) WHERE status='delivered';
