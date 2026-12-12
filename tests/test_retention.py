"""Server retention tests execute inside rollback-only transactions."""
import asyncio
import os
from datetime import datetime, timezone, timedelta

import asyncpg
import pytest
from pydantic import ValidationError

from signalflex import retention
from signalflex.ai_revisions import enqueue_source_revision
from signalflex.migrate import migrate

db = pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')


def test_cleanup_policy_defaults_and_limits():
    defaults = retention.CleanupPolicy()
    assert defaults.interval_hours == 6 and defaults.age_hours == 12
    assert defaults.server_dry_run and defaults.group_dry_run and defaults.group_enabled
    assert retention.CleanupPolicy(interval_hours=12, age_hours=168).interval_hours == 12
    for value in ({'age_hours': 11}, {'age_hours': 169}, {'interval_hours': 24},
                  {'group_dry_run': 'false'}, {'extra_destination': True}):
        with pytest.raises(ValidationError):
            retention.CleanupPolicy(**value)


async def fixture(monkeypatch, case):
    monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
    await migrate()
    conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
    tx = conn.transaction()
    await tx.start()
    try:
        await conn.execute("""INSERT INTO app_settings(key,value) VALUES('destination','-77001')
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""")
        source = await conn.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-1009090,'Retention') RETURNING id")
        await case(conn, source)
    finally:
        await tx.rollback()
        await conn.close()


async def message(conn, source, mid, state='delivered', hours=18, cleanup='kept'):
    msg = await conn.fetchval("""INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at,text,media_reference)
        VALUES($1,$2,now()-make_interval(hours=>$3)-interval '2 seconds',
        now()-make_interval(hours=>$3),'body','{"kind":"photo"}') RETURNING id""", source, mid, hours)
    await conn.execute("""INSERT INTO deliveries(message_id,destination_peer_id,status,delivered_at,sender_type,
        destination_message_ids,cleanup_status) VALUES($1,-77001,$2,now()-make_interval(hours=>$3),'bot',ARRAY[$4::bigint],$5)""",
        msg, state, hours, 900+mid, cleanup)
    return msg


@db
def test_prune_removes_only_expired_settled_history(monkeypatch):
    async def case(conn, source):
        done = await message(conn, source, 1)
        await conn.execute("""INSERT INTO message_revisions(message_id,revision,text,entities_json,content_hash)
            VALUES($1,1,'x','[]','h')""", done)
        kept = [await message(conn, source, i, state) for i, state in enumerate(
            ('pending', 'sending', 'uncertain', 'incomplete', 'failed'), 2)]
        kept += [await message(conn, source, 7, cleanup=None), await message(conn, source, 8, hours=11)]
        await conn.execute("""INSERT INTO ai_jobs(origin,source_id,telegram_message_id,authorized_confirmed,source_label,
            input_text,image,image_mime,input_sha256,status,created_at,updated_at)
            SELECT 'restricted_source',$1,100+n,true,'Sample','hello','x'::bytea,'image/png','fixture-'||n,status,
                now()-interval '14 hours',now()-interval '13 hours'
            FROM unnest(ARRAY['delivered','rejected','queued','processing','failed','sending','needs_review',
                'uncertain','approved']) WITH ORDINALITY AS j(status,n)""", source)
        await conn.execute("INSERT INTO audit_events(actor,action) VALUES('test','retention fixture')")
        await conn.execute("INSERT INTO alerts(kind,resolved_at) VALUES('test',now()-interval '100 days')")
        await conn.execute("INSERT INTO ai_source_checkpoints(source_id,last_message_id) VALUES($1,108)", source)
        preview = await retention._sweep(conn, retention.CleanupPolicy())
        assert preview['messages'] >= 1 and preview['ai_jobs'] >= 2
        assert await conn.fetchval("SELECT text FROM messages WHERE id=$1", done) == 'body'
        assert not await conn.fetchval('SELECT count(*) FROM stats_messages WHERE id=$1', done)
        active = retention.CleanupPolicy(server_dry_run=False)
        await retention._sweep(conn, active, batch=1)
        assert set(await conn.fetchval('SELECT array_agg(id) FROM messages WHERE source_id=$1', source)) == set(kept)
        assert await conn.fetchval("SELECT count(*) FROM ai_jobs WHERE source_id=$1", source) == 7
        assert not await conn.fetchval('SELECT count(*) FROM message_revisions WHERE message_id=$1', done)
        assert await conn.fetchval("SELECT count(*) FROM alerts WHERE kind='test'") >= 1
        assert await conn.fetchval("SELECT count(*) FROM audit_events WHERE action='retention fixture'") == 1
        assert await conn.fetchval("SELECT last_message_id FROM ai_source_checkpoints WHERE source_id=$1", source) == 108
        job, created = await enqueue_source_revision(conn, source_id=source, telegram_message_id=101,
            source_label='Sample', text='hello', image=None, mime=None, posted_at=datetime.now(timezone.utc))
        assert not created and job['id']
        assert not any((await retention._sweep(conn, active)).values())
    asyncio.run(fixture(monkeypatch, case))


@db
def test_exact_metric_facts_survive_cleanup_for_every_window_and_ledger_expiry(monkeypatch):
    async def case(conn, source):
        for mid, hours in enumerate([2, 16, 48, 168, 240, 650, 24*420], 1):
            await message(conn, source, mid, hours=hours)
        receipt = await conn.fetchval("""SELECT d.id FROM deliveries d JOIN messages m ON d.message_id=m.id
            WHERE m.source_id=$1 AND m.telegram_message_id=7""", source)
        await conn.execute("""INSERT INTO signal_ledger(origin,receipt_id,source_id,source_title,source_message_ids,
            destination_peer_id,delivered_at,kind,status)
            VALUES('direct',$1,$2,'Sample',ARRAY[7],-77001,now()-interval '420 days','signal','open')""", receipt, source)
        job = await conn.fetchval("""INSERT INTO ai_jobs(source_id,authorized_confirmed,source_label,input_text,
            input_sha256,status,created_at,updated_at) VALUES($1,true,'Sample','private','sample-metric','rejected',
            now()-interval '420 days',now()-interval '420 days') RETURNING id""", source)
        call = await conn.fetchval("""INSERT INTO ai_calls(at,connection_name,provider,model,ok,input_tokens,output_tokens,
            cost_usd,job_id) VALUES(now()-interval '420 days','sample','openrouter','fixture',true,113,17,0.00000123,$1)
            RETURNING id""", job)
        await conn.execute("""INSERT INTO ai_usage(day,model,input_tokens,output_tokens)
            VALUES(current_date-420,'fixture',113,17)""")

        async def snapshot():
            # Exact row equality guarantees identical time bins and percentiles.
            rows = [await conn.fetch("""SELECT m.*,d.* FROM metric_messages m JOIN metric_deliveries d ON d.message_id=m.id
                WHERE source_id=$1 AND captured_at>now()-make_interval(hours=>$2) ORDER BY m.id,d.id""",
                source, hours) for hours in (24, 168, 240, 720, 24*500, 24*36500)]
            rows += [await conn.fetch('SELECT * FROM metric_ai_jobs WHERE id=$1', job),
                     await conn.fetch('SELECT * FROM metric_ai_calls WHERE id=$1', call),
                     await conn.fetch("SELECT * FROM ai_usage WHERE model='fixture'")]
            from signalflex.overview_metrics import report_metrics
            from signalflex.signal_format import BDT
            old = (await conn.fetchval('SELECT now()')).astimezone(BDT).date() - timedelta(days=420)
            rows.extend([await report_metrics(conn, p) for p in ('24h','7d','30d','all')])
            rows.append(await report_metrics(conn, 'custom', old, old))
            return rows

        from signalflex.signal_ledger import backfill
        await backfill(conn)
        before = await snapshot()
        await retention._sweep(conn, retention.CleanupPolicy(server_dry_run=False))
        assert not await conn.fetchval('SELECT count(*) FROM ai_jobs WHERE id=$1', job)
        assert not await conn.fetchval("SELECT count(*) FROM signal_ledger WHERE receipt_id=$1 AND origin='direct'", receipt)
        assert before == await snapshot()
        # Explicit call log clearing is independent of permanent totals.
        await conn.execute('DELETE FROM ai_calls WHERE id=$1', call)
        assert before == await snapshot()
        assert not any((await retention._sweep(conn, retention.CleanupPolicy(server_dry_run=False))).values())
        assert before == await snapshot()
    asyncio.run(fixture(monkeypatch, case))


@db
def test_failed_rollup_rolls_back_earlier_batches(monkeypatch):
    async def case(conn, source):
        first = await message(conn, source, 1)
        second = await message(conn, source, 2)
        await conn.execute(f'ALTER TABLE stats_messages ADD CONSTRAINT fail_second CHECK(id<>{second})')
        with pytest.raises(asyncpg.CheckViolationError):
            async with conn.transaction():
                await retention._sweep(conn, retention.CleanupPolicy(server_dry_run=False), batch=1)
        assert await conn.fetchval('SELECT count(*) FROM messages WHERE source_id=$1', source) == 2
        assert not await conn.fetchval('SELECT count(*) FROM stats_messages WHERE id=$1', first)
    asyncio.run(fixture(monkeypatch, case))
