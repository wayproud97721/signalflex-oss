CREATE OR REPLACE FUNCTION classify_alert_severity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 NEW.severity := CASE
 WHEN NEW.kind IN ('collector_error','source_recovery_error','heartbeat_failed','delivery_failed','delivery_uncertain','delivery_incomplete','media_incomplete','bot_unavailable','edit_failed','edit_incomplete','edit_uncertain','runtime_failure') THEN 'critical'
 WHEN NEW.kind IN ('delivery_backlog','edit_backlog') THEN 'warning'
 ELSE 'info' END;
 RETURN NEW;
END $$;
UPDATE alerts SET kind=kind WHERE kind IN ('runtime_failure','media_incomplete','edit_backlog');
