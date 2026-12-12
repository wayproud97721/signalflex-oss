"""Retained workspace history for the owner-only Overview graph."""

import json


# Each window is [start, end). The hourly chart is exactly 24 hours; the
# calendar view starts at midnight in Dhaka six days ago and includes today.
# Aggregate captures and receipts independently: a single message may fan out
# to multiple destinations or be delivered much later. Each stream is scanned
# once over a bounded interval, not queried once per bucket.
_QUERY = """
WITH bounds AS (
    SELECT now() AS stop, now() - interval '24 hours' AS recent,
        now() - interval '48 hours' AS previous,
        date_trunc('day',now() AT TIME ZONE 'Asia/Dhaka') AT TIME ZONE 'Asia/Dhaka'
            - interval '144 hours' AS week
), bins AS (
    SELECT 'daily' AS period, n, week + n * interval '24 hours' AS start_at
    FROM bounds CROSS JOIN generate_series(0,6) n
    UNION ALL
    SELECT 'hourly', n, recent+n*interval '1 hour'
    FROM bounds CROSS JOIN generate_series(0,23) n
), counts AS (
    SELECT bucket.period, bucket.n, count(*) AS messages
    FROM messages m CROSS JOIN bounds CROSS JOIN LATERAL (VALUES
        ('daily', floor(extract(epoch FROM m.captured_at-week)/86400)::int),
        ('hourly', floor(extract(epoch FROM m.captured_at-recent)/3600)::int)
    ) bucket(period,n)
    WHERE m.captured_at>=week AND m.captured_at<stop AND bucket.n>=0
    GROUP BY bucket.period, bucket.n
), receipts AS (
    SELECT bucket.period, bucket.n, count(*) AS deliveries,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM d.delivered_at-m.posted_at))
            FILTER (WHERE bucket.period!='hourly') AS p95
    FROM deliveries d JOIN messages m ON m.id=d.message_id CROSS JOIN bounds
    CROSS JOIN LATERAL (VALUES
        ('daily', floor(extract(epoch FROM d.delivered_at-week)/86400)::int),
        ('hourly', floor(extract(epoch FROM d.delivered_at-recent)/3600)::int),
        ('prior', CASE WHEN d.delivered_at>=previous AND d.delivered_at<recent THEN 0 END)
    ) bucket(period,n)
    WHERE d.status='delivered' AND d.delivered_at>=week AND d.delivered_at<stop AND bucket.n>=0
    GROUP BY bucket.period, bucket.n
), outcomes AS (
    SELECT bucket.period, bucket.n,
        100.0 * count(*) FILTER (WHERE d.status='delivered') / count(*) AS rate
    FROM messages m JOIN deliveries d ON d.message_id=m.id CROSS JOIN bounds
    CROSS JOIN LATERAL (VALUES
        ('daily', floor(extract(epoch FROM m.captured_at-week)/86400)::int),
        ('rolling', floor(extract(epoch FROM m.captured_at-previous)/86400)::int)
    ) bucket(period,n)
    WHERE m.captured_at>=week AND m.captured_at<stop AND bucket.n>=0
      AND d.status IN ('delivered','failed','incomplete','uncertain')
    GROUP BY bucket.period, bucket.n
), series AS (
    SELECT period, n,
        to_char(start_at AT TIME ZONE 'Asia/Dhaka',
            CASE WHEN period='daily' THEN 'DD Mon' ELSE 'HH24:MI' END) AS label,
        COALESCE(messages,0) AS messages, COALESCE(deliveries,0) AS deliveries, p95, rate
    FROM bins LEFT JOIN counts USING(period,n) LEFT JOIN receipts USING(period,n)
    LEFT JOIN outcomes USING(period,n)
), busiest AS (
    SELECT s.title, count(*) AS messages
    FROM messages m JOIN sources s ON s.id=m.source_id CROSS JOIN bounds
    WHERE m.captured_at>=recent AND m.captured_at<stop
    GROUP BY s.id ORDER BY messages DESC, s.id LIMIT 5
)
SELECT json_build_object(
    'daily', json_agg(series ORDER BY n) FILTER (WHERE period='daily'),
    'hourly', json_agg(series ORDER BY n) FILTER (WHERE period='hourly'),
    'rate', (SELECT rate FROM outcomes WHERE period='rolling' AND n=1),
    'prior_rate', (SELECT rate FROM outcomes WHERE period='rolling' AND n=0),
    'prior_p95', (SELECT p95 FROM receipts WHERE period='prior'),
    'yesterday', (SELECT count(*) FROM messages CROSS JOIN bounds
                  WHERE captured_at>=week+interval '120 hours' AND captured_at<recent),
    'sources', COALESCE((SELECT json_agg(busiest) FROM busiest),'[]')
) FROM series
"""


async def overview_metrics(pool):
    return json.loads(await pool.fetchval(_QUERY))
