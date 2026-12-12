-- Keep exact event facts. Floating hourly windows and percentile_cont cannot
-- be reconstructed from counts or averages of already rounded percentiles.
-- No archive table has an FK to its disposable input.
ALTER TABLE ai_calls ADD COLUMN job_id bigint;
CREATE INDEX ai_calls_job ON ai_calls(job_id) WHERE job_id IS NOT NULL;
ALTER TABLE ai_jobs ADD COLUMN cleanup_status text CHECK (cleanup_status IN ('kept','deleted','failed'));
ALTER TABLE ai_jobs ADD COLUMN cleanup_vision text;
ALTER TABLE deliveries ADD COLUMN cleanup_vision text;
CREATE INDEX ai_cleanup_due ON ai_jobs(delivered_at) WHERE status='delivered' AND cleanup_status IS NULL;

CREATE VIEW live_messages AS
    SELECT id,source_id,telegram_message_id,telegram_grouped_id,captured_by_account_id,
        posted_at,captured_at,media_reference IS NOT NULL AS has_media
    FROM messages;

CREATE VIEW live_edit_jobs AS
    SELECT id,delivery_id,message_id,status,synced_at FROM edit_jobs;

CREATE VIEW live_ai_jobs AS
    SELECT id,source_id,telegram_message_id,destination_peer_id,destination_thread_id,origin,method,model,status,
        created_at,updated_at,posted_at,delivered_at,processing_started_at,processing_completed_at,
        standardized_output,revision,extraction->>'kind' AS kind
    FROM ai_jobs;

CREATE VIEW live_ai_calls AS
    SELECT id,at,connection_id,connection_name,provider,model,purpose,ok,is_test,fallback,
        error_kind,input_tokens,output_tokens,cost_usd,cost_source,latency_ms,job_id
    FROM ai_calls;

-- Cache the kind in the stats table before the separate 30-day ledger expires.
CREATE TABLE stats_deliveries AS
    SELECT d.id,d.message_id,d.destination_peer_id,d.destination_thread_id,d.status,
        d.delivered_at,d.routing_id,d.attempt_count,l.kind AS signal_kind,false AS archived
    FROM deliveries d LEFT JOIN signal_ledger l ON l.origin='direct' AND l.receipt_id=d.id;
CREATE VIEW live_deliveries AS
    SELECT d.id,d.message_id,d.destination_peer_id,d.destination_thread_id,d.status,
        d.delivered_at,d.routing_id,d.attempt_count,coalesce(l.kind,s.signal_kind) AS signal_kind
    FROM deliveries d LEFT JOIN signal_ledger l ON l.origin='direct' AND l.receipt_id=d.id
    LEFT JOIN stats_deliveries s ON s.id=d.id;

CREATE FUNCTION preserve_metric() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    copied integer;
BEGIN
    -- Use the same projection before and after cleanup. A failed copy aborts
    -- the deleting transaction, including all earlier rows in the run.
    EXECUTE format('INSERT INTO %I SELECT *, true FROM %I WHERE id=$1
        ON CONFLICT(id) DO UPDATE SET (%s,archived) = (%s,true)',
        'stats_' || TG_TABLE_NAME, 'live_' || TG_TABLE_NAME, TG_ARGV[0], TG_ARGV[1])
        USING OLD.id;
    GET DIAGNOSTICS copied = ROW_COUNT;
    IF copied <> 1 THEN
        RAISE EXCEPTION 'Failed to archive a metric';
    END IF;
    RETURN OLD;
END $$;

DO $$
DECLARE
    tab text;
    columns_sql text;
    excluded_sql text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['messages','deliveries','edit_jobs','ai_jobs','ai_calls'] LOOP
        IF tab <> 'deliveries' THEN
            EXECUTE format('CREATE TABLE %I AS SELECT *,false AS archived FROM %I',
                'stats_' || tab, 'live_' || tab);
        END IF;
        EXECUTE format('ALTER TABLE %I ADD PRIMARY KEY(id), ALTER COLUMN archived SET NOT NULL', 'stats_' || tab);
        SELECT string_agg(quote_ident(attname),',' ORDER BY attnum),
            string_agg('excluded.' || quote_ident(attname),',' ORDER BY attnum)
        INTO columns_sql, excluded_sql FROM pg_attribute
        WHERE attrelid=('live_' || tab)::regclass AND attnum>0 AND NOT attisdropped;
        EXECUTE format('CREATE VIEW %I AS SELECT * FROM %I UNION ALL SELECT %s FROM %I WHERE archived',
            'metric_' || tab, 'live_' || tab, columns_sql, 'stats_' || tab);
        EXECUTE format('CREATE TRIGGER preserve_metric BEFORE DELETE ON %I
            FOR EACH ROW EXECUTE FUNCTION preserve_metric(%L,%L)', tab, columns_sql, excluded_sql);
    END LOOP;
END $$;

CREATE INDEX stats_message_source ON stats_messages(source_id,telegram_message_id) WHERE archived;
CREATE INDEX stats_message_album ON stats_messages(source_id,telegram_grouped_id) WHERE archived AND telegram_grouped_id IS NOT NULL;
CREATE INDEX stats_ai_source ON stats_ai_jobs(source_id,telegram_message_id) WHERE archived;
CREATE INDEX stats_messages_window ON stats_messages(captured_at) WHERE archived;
CREATE INDEX stats_delivery_window ON stats_deliveries(delivered_at) WHERE archived;
CREATE INDEX stats_delivery_message ON stats_deliveries(message_id) WHERE archived;
CREATE INDEX stats_ai_window ON stats_ai_jobs(created_at) WHERE archived;
CREATE INDEX stats_calls_window ON stats_ai_calls(at) WHERE archived;

-- Keep the classification if another active job prevents queue cleanup
-- for more than the ledger's 30 days.
CREATE FUNCTION preserve_signal_kind() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.origin='direct' THEN
        INSERT INTO stats_deliveries SELECT *,false FROM live_deliveries WHERE id=OLD.receipt_id
        ON CONFLICT(id) DO UPDATE SET signal_kind=OLD.kind;
        UPDATE stats_deliveries SET signal_kind=OLD.kind WHERE id=OLD.receipt_id;
    END IF;
    RETURN OLD;
END $$;
CREATE TRIGGER preserve_signal_kind BEFORE DELETE ON signal_ledger
    FOR EACH ROW EXECUTE FUNCTION preserve_signal_kind();

-- Cover legacy restricted inputs that bypass the revision helper. A new
-- manual retest has no source/message identity and is outside this guard.
CREATE FUNCTION prevent_archived_ai_replay() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.source_id IS NOT NULL AND NEW.telegram_message_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM stats_ai_jobs WHERE archived AND source_id=NEW.source_id
            AND telegram_message_id=NEW.telegram_message_id AND revision>=NEW.revision
    ) THEN
        RETURN NULL;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER prevent_archived_ai_replay BEFORE INSERT ON ai_jobs
    FOR EACH ROW EXECUTE FUNCTION prevent_archived_ai_replay();

-- Historical usage stays on its original quota day. The separate call stream
-- retains unrounded dollars, exact timestamps and individual model attribution.
CREATE VIEW metric_model_hours AS
SELECT date_trunc('hour', at AT TIME ZONE 'Asia/Dhaka') AS dhaka_hour, model,
    count(*) calls,sum(input_tokens) input_tokens,sum(output_tokens) output_tokens,
    sum(cost_usd) cost_usd,count(*) FILTER(WHERE ok AND cost_source='unknown') unpriced
FROM metric_ai_calls GROUP BY 1,2;
