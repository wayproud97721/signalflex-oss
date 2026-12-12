ALTER TABLE alerts ADD COLUMN severity text NOT NULL DEFAULT 'info'
    CHECK(severity IN ('info','warning','critical'));
CREATE FUNCTION classify_alert_severity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.severity := CASE
        WHEN NEW.kind IN ('collector_error','source_recovery_error','heartbeat_failed','delivery_failed','delivery_uncertain') THEN 'critical'
        WHEN NEW.kind='delivery_backlog' THEN 'warning'
        ELSE 'info' END;
    RETURN NEW;
END $$;
CREATE TRIGGER alerts_severity BEFORE INSERT OR UPDATE OF kind ON alerts
    FOR EACH ROW EXECUTE FUNCTION classify_alert_severity();
UPDATE alerts SET kind=kind;
ALTER TABLE alert_notifications ADD COLUMN phase text NOT NULL DEFAULT 'active'
    CHECK(phase IN ('active','recovery'));
ALTER TABLE alert_notifications DROP CONSTRAINT alert_notifications_pkey;
ALTER TABLE alert_notifications ADD PRIMARY KEY(alert_id,channel,phase);
