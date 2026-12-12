"""Permanent owner reports across the raw-to-archive boundary."""
import asyncio
import os
from datetime import timedelta

import asyncpg
import pytest
from fastapi import HTTPException

from signalflex.migrate import migrate
from signalflex.overview_metrics import report_metrics
from signalflex.signal_format import BDT


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_main_ranges_survive_rollup_and_year_old_data(monkeypatch):
    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("""DELETE FROM app_settings WHERE key IN ('destination','destination_thread_id');
                INSERT INTO app_settings(key,value) VALUES('destination','-951');
                INSERT INTO sources(id,telegram_peer_id,title) OVERRIDING SYSTEM VALUE VALUES(-951,-960,'Sample');
                INSERT INTO destination_routes(id,label,peer_id,verified_bot_id) OVERRIDING SYSTEM VALUE
                VALUES(-951,'Additional',-952,99)""")
            for i, age in enumerate((1, 48, 250, 9600)):
                mid = -960-i
                await conn.execute("""INSERT INTO messages(id,source_id,telegram_message_id,posted_at,captured_at,text)
                    OVERRIDING SYSTEM VALUE VALUES($1,-951,$2,now()-$3*interval '1 hour'-interval '3 seconds',
                    now()-$3*interval '1 hour','sample')""", mid, 1+i, age)
                await conn.execute("""INSERT INTO deliveries(message_id,destination_peer_id,status,delivered_at,routing_id)
                    VALUES($1,-951,'delivered',now()-$2*interval '1 hour',NULL),
                          ($1,-952,'delivered',now()-$2*interval '1 hour',-951)""", mid, age)
                await conn.execute("""INSERT INTO ai_calls(at,connection_name,provider,model,ok,input_tokens,output_tokens,cost_usd,cost_source)
                    VALUES(now()-$1*interval '1 hour','Sample','openrouter','sample:free',true,13,7,.002,'provider')""", age)
            old = (await conn.fetchval('SELECT now()')).astimezone(BDT).date() - timedelta(days=400)
            async def ranges():
                return [await report_metrics(conn, period) for period in ('24h','7d','30d','all')] + [
                    await report_metrics(conn, 'custom', old, old)]
            before = await ranges()
            for record, expected in zip(before, (1,2,3,4,1)):
                sample = next(s for s in record['sources'] if s['source_id'] == -951)
                assert sample['messages'] == sample['delivered'] == expected
                assert sample['average'] == sample['p50'] == sample['p95'] == 3
                assert record['totals']['tokens'] >= 20*expected and record['totals']['cost'] >= .002*expected
            for _ in range(2):
                await conn.execute("""DELETE FROM deliveries WHERE destination_peer_id IN (-951,-952);
                    DELETE FROM messages WHERE source_id=-951;
                    DELETE FROM ai_calls WHERE model='sample:free'""")
                assert await ranges() == before
            # Contrast one slow AI receipt with a direct receipt in the same time bucket.
            await conn.execute("""INSERT INTO ai_jobs(id,source_id,origin,authorized_confirmed,
                    source_label,input_sha256,telegram_message_id,status,destination_peer_id,
                    created_at,posted_at,delivered_at) OVERRIDING SYSTEM VALUE
                VALUES(-959,-951,'restricted_source',true,'Sample','sample-mixed-times',17,'delivered',-951,
                    now()-interval '400 days',now()-interval '400 days 68 seconds',now()-interval '400 days');
                INSERT INTO ai_calls(at,connection_name,provider,model,ok,job_id) VALUES
                    (now()-interval '400 days','Sample','openrouter','sample:free',true,-959),
                    (now()-interval '400 days','Sample','openrouter','openrouter/free',true,-959),
                    (now()-interval '400 days','Sample','openrouter','sample-paid',true,-959),
                    (now()-interval '400 days','Sample','openrouter','sample-paid',false,-959)""")
            mixed = await report_metrics(conn, 'custom', old, old)
            sample = next(s for s in mixed['sources'] if s['source_id'] == -951)
            assert sample['p95'] == sample['p50'] == sample['average'] == 3
            assert sample['ai_p95'] == 68 and sample['delivered'] == 2
            assert sample['cost'] == 0 and sample['unpriced'] == 1
            assert mixed['totals']['p95'] == 3 and mixed['totals']['ai_p95'] == 68
            assert [r['p95'] for r in mixed['series'] if r['p95'] is not None] == [3]
            await conn.execute('DELETE FROM ai_calls WHERE job_id=-959')
            await conn.execute('DELETE FROM ai_jobs WHERE id=-959')
            assert await report_metrics(conn, 'custom', old, old) == mixed
            with pytest.raises(HTTPException):
                await report_metrics(conn, 'custom', old, old-timedelta(days=1))
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(run())
