-- Route deletion clears routing_id on retained deliveries. The peer and
-- topic must also match the primary destination for reporting.
CREATE VIEW main_deliveries AS
SELECT d.* FROM metric_deliveries d
WHERE d.routing_id IS NULL
  AND d.destination_peer_id::text = (SELECT value FROM app_settings WHERE key='destination')
  AND d.destination_thread_id IS NOT DISTINCT FROM
      (SELECT value::bigint FROM app_settings WHERE key='destination_thread_id');

CREATE VIEW main_analyses AS
SELECT j.* FROM metric_ai_jobs j
WHERE j.destination_peer_id IS NULL OR
      (j.destination_peer_id::text = (SELECT value FROM app_settings WHERE key='destination')
       AND j.destination_thread_id IS NOT DISTINCT FROM
           (SELECT value::bigint FROM app_settings WHERE key='destination_thread_id'));
