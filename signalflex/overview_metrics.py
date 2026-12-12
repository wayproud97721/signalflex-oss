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
    FROM metric_messages m CROSS JOIN bounds CROSS JOIN LATERAL (VALUES
        ('daily', floor(extract(epoch FROM m.captured_at-week)/86400)::int),
        ('hourly', floor(extract(epoch FROM m.captured_at-recent)/3600)::int)
    ) bucket(period,n)
    WHERE m.captured_at>=week AND m.captured_at<stop AND bucket.n>=0
    GROUP BY bucket.period, bucket.n
), receipts AS (
    SELECT bucket.period, bucket.n, count(*) AS deliveries,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM d.delivered_at-m.posted_at))
            FILTER (WHERE bucket.period!='hourly') AS p95
    FROM main_deliveries d JOIN metric_messages m ON m.id=d.message_id CROSS JOIN bounds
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
    FROM metric_messages m JOIN main_deliveries d ON d.message_id=m.id CROSS JOIN bounds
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
    FROM metric_messages m JOIN sources s ON s.id=m.source_id CROSS JOIN bounds
    WHERE m.captured_at>=recent AND m.captured_at<stop
    GROUP BY s.id ORDER BY messages DESC, s.id LIMIT 5
)
SELECT json_build_object(
    'daily', json_agg(series ORDER BY n) FILTER (WHERE period='daily'),
    'hourly', json_agg(series ORDER BY n) FILTER (WHERE period='hourly'),
    'rate', (SELECT rate FROM outcomes WHERE period='rolling' AND n=1),
    'prior_rate', (SELECT rate FROM outcomes WHERE period='rolling' AND n=0),
    'prior_p95', (SELECT p95 FROM receipts WHERE period='prior'),
    'yesterday', (SELECT count(*) FROM metric_messages CROSS JOIN bounds
                  WHERE captured_at>=week+interval '120 hours' AND captured_at<recent),
    'sources', COALESCE((SELECT json_agg(busiest) FROM busiest),'[]')
) FROM series
"""


async def overview_metrics(pool):
    return json.loads(await pool.fetchval(_QUERY))


# All event streams use one PostgreSQL snapshot. Raw facts and archived facts
# share a projection, so crossing a retention boundary cannot double count.
_REPORT = """
WITH bounds AS (
    SELECT $1::timestamptz AS lo, $2::timestamptz AS hi, $3::int AS bins
), receipts AS (
    SELECT m.source_id,m.captured_at,m.posted_at,d.delivered_at,d.status,m.has_media,
        d.signal_kind='signal' AS copied,false AS ai
    FROM metric_messages m JOIN main_deliveries d ON d.message_id=m.id
    UNION ALL
    SELECT source_id,created_at,coalesce(posted_at,created_at),delivered_at,status,false,false,true
    FROM main_analyses
), events AS (
    SELECT source_id,captured_at AS at,'received' AS event,NULL::text AS status,
           false AS media,false AS copied,false AS ai,NULL::numeric AS latency,
           0 AS tokens,0::numeric AS cost,false AS unknown
    FROM metric_messages,bounds WHERE captured_at>=lo AND captured_at<hi
    UNION ALL
    SELECT source_id,created_at,'received',NULL,false,false,true,NULL,0,0,false
    FROM main_analyses,bounds WHERE created_at>=lo AND created_at<hi
        AND origin='restricted_source' AND revision=1
    UNION ALL
    SELECT source_id,coalesce(delivered_at,captured_at),'outcome',status,has_media,copied,ai,
        CASE WHEN status='delivered' THEN extract(epoch FROM delivered_at-posted_at) END,0,0,false
    FROM receipts,bounds WHERE coalesce(delivered_at,captured_at)>=lo AND coalesce(delivered_at,captured_at)<hi
    UNION ALL
    SELECT j.source_id,c.at,'call',NULL,false,false,true,NULL,
        c.input_tokens::bigint+c.output_tokens,c.cost_usd,
        c.ok AND c.cost_usd IS NULL AND NOT (c.provider='openrouter'
            AND (lower(trim(c.model)) LIKE '%:free' OR lower(trim(c.model))='openrouter/free'))
    FROM metric_ai_calls c LEFT JOIN main_analyses j ON c.job_id=j.id CROSS JOIN bounds
    WHERE c.at>=lo AND c.at<hi AND (c.job_id IS NULL OR j.id IS NOT NULL)
), grouped AS (
    SELECT source_id,grouping(source_id) AS total,
        count(*) FILTER (WHERE event='received') AS messages,
        count(*) FILTER (WHERE status='delivered') AS delivered,
        count(*) FILTER (WHERE status='delivered' AND media) AS media,
        count(*) FILTER (WHERE status='delivered' AND copied) AS signals,
        count(*) FILTER (WHERE ai AND status='delivered') AS analyses,
        count(*) FILTER (WHERE ai AND status='needs_review') AS held,
        count(*) FILTER (WHERE ai AND status='rejected') AS rejected,
        count(*) FILTER (WHERE event='call') AS calls,
        coalesce(sum(tokens),0) AS tokens,coalesce(sum(cost),0) AS cost,
        count(*) FILTER (WHERE unknown) AS unpriced,
        avg(latency) FILTER (WHERE NOT ai) AS average,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY latency) FILTER (WHERE NOT ai) AS p50,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY latency) FILTER (WHERE NOT ai) AS p95,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY latency) FILTER (WHERE ai) AS ai_p95,
        100.0 * count(*) FILTER (WHERE status='delivered') /
            nullif(count(*) FILTER (WHERE status IN ('delivered','failed','incomplete','uncertain')),0) AS rate
    FROM events GROUP BY GROUPING SETS ((source_id),())
), bucket AS (
    SELECT floor(extract(epoch FROM at-lo)*bins/extract(epoch FROM hi-lo))::int AS n,
        count(*) FILTER (WHERE event='received') AS messages,
        count(*) FILTER (WHERE status='delivered') AS deliveries,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY latency) FILTER (WHERE NOT ai) AS p95,
        100.0 * count(*) FILTER (WHERE status='delivered') /
            nullif(count(*) FILTER (WHERE status IN ('delivered','failed','incomplete','uncertain')),0) AS rate
    FROM events,bounds GROUP BY 1
), series AS (
    SELECT n, to_char((lo+(hi-lo)*n/bins) AT TIME ZONE 'Asia/Dhaka',
        CASE WHEN hi-lo<=interval '24 hours' THEN 'HH24:MI'
             WHEN hi-lo>interval '360 days' THEN 'DD Mon YY' ELSE 'DD Mon' END) AS label,
        coalesce(messages,0) AS messages,coalesce(deliveries,0) AS deliveries,p95,rate
    FROM bounds CROSS JOIN LATERAL generate_series(0,bins-1) n LEFT JOIN bucket USING(n)
), edits AS (
    SELECT j.status,count(*) AS amount FROM metric_edit_jobs j
    JOIN main_deliveries d ON d.id=j.delivery_id JOIN metric_messages m ON m.id=j.message_id
    CROSS JOIN bounds WHERE coalesce(j.synced_at,m.captured_at)>=lo AND coalesce(j.synced_at,m.captured_at)<hi
    GROUP BY j.status
), states AS (
    SELECT status,count(*) AS amount FROM events WHERE event='outcome' GROUP BY status
)
SELECT json_build_object(
    'totals',(SELECT row_to_json(g) FROM grouped g WHERE total=1),
    'series',(SELECT json_agg(series ORDER BY n) FROM series),
    'sources',coalesce((SELECT json_agg(to_jsonb(g)||jsonb_build_object('title',
        coalesce(s.title,CASE WHEN g.source_id IS NULL THEN 'Unattributed' ELSE 'Archived source' END))
        ORDER BY messages DESC, g.source_id) FROM grouped g LEFT JOIN sources s ON s.id=g.source_id WHERE total=0),'[]'),
    'deliveries',coalesce((SELECT json_object_agg(status,amount) FROM states),'{}'),
    'edits',coalesce((SELECT json_object_agg(status,amount) FROM edits),'{}'))
"""


async def report_metrics(pool, period, start=None, end=None):
    from datetime import date, datetime, time, timedelta
    from fastapi import HTTPException
    from signalflex.signal_format import BDT

    now = await pool.fetchval('SELECT now()')
    today = now.astimezone(BDT).date()
    if period == '24h':
        lo, hi, bins = now - timedelta(hours=24), now, 24
    else:
        if period in ('7d', '30d'):
            start, end = today - timedelta(days=int(period[:-1])-1), today
        elif period == 'all':
            first = await pool.fetchval("""SELECT least(
                (SELECT min(captured_at) FROM metric_messages),
                (SELECT min(delivered_at) FROM main_deliveries),
                (SELECT min(created_at) FROM main_analyses),
                (SELECT min(at) FROM metric_ai_calls))""")
            start, end = min((first or now).astimezone(BDT).date(), today), today
        elif period != 'custom' or not start or not end or start > end or end >= date.max or start.year < 1970:
            raise HTTPException(422, 'Choose a valid date range in Dhaka time.')
        lo = datetime.combine(start, time.min, BDT)
        hi = datetime.combine(end + timedelta(days=1), time.min, BDT)
        days = (end - start).days + 1
        bins = 24 if days == 1 else min(days, 60)
    return json.loads(await pool.fetchval(_REPORT, lo, hi, bins))
