import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from signalflex.ai_revisions import content_hash, enqueue_source_revision
from signalflex.migrate import migrate


def test_content_hash_distinguishes_original_inputs():
    assert content_hash('BUY', b'image') == content_hash('BUY', b'image')
    assert len({content_hash(None, b'x'), content_hash('', b'x'),
        content_hash('a', b'bc'), content_hash('ab', b'c')}) == 4


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_source_revisions_are_concurrent_safe_and_preserve_original_receipts(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=6)
        source_id = await pool.fetchval("INSERT INTO sources(title,telegram_peer_id) VALUES($1,$2) RETURNING id",
            'revision-' + uuid.uuid4().hex[:8], -1000000000000 - uuid.uuid4().int % 1000000000)
        when = datetime.now(timezone.utc)
        base = dict(source_id=source_id, telegram_message_id=77, source_label='Revision test',
            text='BUY original', image=b'image-1', mime='image/png', posted_at=when, standardized_output=True)

        async def enqueue(**overrides):
            async with pool.acquire() as conn:
                return await enqueue_source_revision(conn, **{**base, **overrides})

        try:
            first = await asyncio.gather(*(enqueue() for _ in range(4)))
            assert sum(created for _, created in first) == 1
            original = first[0][0]
            assert all(row['id'] == original['id'] for row, _ in first)
            assert original['revision'] == 1 and original['root_job_id'] == original['id']
            assert original['standardized_output'] is True
            assert original['parent_job_id'] is None and original['original_status'] == 'pending'
            await pool.execute("""UPDATE ai_jobs SET status='delivered',destination_peer_id=-10055,
                destination_thread_id=8,destination_message_ids=ARRAY[101,102]::bigint[],delivered_at=now(),
                original_status='delivered',original_message_ids=ARRAY[99]::bigint[],original_peer_id=-10055,
                original_thread_id=8,original_delivered_at=now(),signal_data=$2::jsonb,
                processing_started_at=now(),processing_completed_at=now() WHERE id=$1""",
                original['id'], json.dumps({'direction': 'BUY', 'entry': '3500'}))
            edits = await asyncio.gather(*(enqueue(text='BUY edited', edited_at=when + timedelta(seconds=1)) for _ in range(4)))
            assert sum(created for _, created in edits) == 1
            revision = edits[0][0]
            assert revision['revision'] == 2 and revision['root_job_id'] == original['id']
            assert revision['parent_job_id'] == original['id']
            assert revision['original_message_ids'] == [] and revision['original_status'] == 'pending'
            saved = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', original['id'])
            assert saved['input_text'] == 'BUY original' and saved['image'] == b'image-1'
            assert saved['destination_message_ids'] == [101, 102] and saved['original_message_ids'] == [99]
            assert saved['status'] == 'delivered'
            stale, created = await enqueue(text='stale event', edited_at=when)
            assert not created and stale['id'] == revision['id']
            reverted, created = await enqueue(edited_at=when + timedelta(seconds=2))
            assert created and reverted['revision'] == 3
            assert reverted['parent_job_id'] == revision['id'] and reverted['root_job_id'] == original['id']
            assert reverted['input_sha256'] != original['input_sha256']
            # Existing 4096-character storage limit must not truncate unlimited TP summaries.
            await pool.execute('UPDATE ai_jobs SET output_text=$2 WHERE id=$1', reverted['id'], 'x' * 10000)
            assert await pool.fetchval('SELECT length(output_text) FROM ai_jobs WHERE id=$1', reverted['id']) == 10000
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source_id)
            await pool.execute('DELETE FROM sources WHERE id=$1', source_id)
            await pool.close()
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_legacy_source_input_deduplicates_and_expired_input_requires_new_edit(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=3)
        source_id = await pool.fetchval("INSERT INTO sources(title,telegram_peer_id) VALUES($1,$2) RETURNING id",
            'legacy-revision-' + uuid.uuid4().hex[:8], -1000000000000 - uuid.uuid4().int % 1000000000)
        when = datetime.now(timezone.utc)
        try:
            original_id = await pool.fetchval("""INSERT INTO ai_jobs(origin,authorized_confirmed,source_label,
                input_text,input_sha256,source_id,telegram_message_id,posted_at)
                VALUES('restricted_source',true,'legacy','old',$1,$2,88,$3) RETURNING id""",
                uuid.uuid4().hex, source_id, when)
            args = dict(source_id=source_id, telegram_message_id=88, source_label='legacy',
                text='old', image=None, mime=None, posted_at=when)
            async with pool.acquire() as conn:
                same, created = await enqueue_source_revision(conn, **args)
                assert not created and same['id'] == original_id and same['content_sha256']
                assert same['standardized_output'] is False
                edited, created = await enqueue_source_revision(conn, **{**args, 'text': 'new'})
                assert created and edited['root_job_id'] == original_id and edited['parent_job_id'] == original_id
                await conn.execute('UPDATE ai_jobs SET input_text=NULL,content_sha256=NULL WHERE id=$1', edited['id'])
                unknown, created = await enqueue_source_revision(conn, **args)
                assert not created and unknown['id'] == edited['id']
                newer, created = await enqueue_source_revision(conn, **{**args, 'edited_at': when + timedelta(seconds=5)})
                assert created and newer['revision'] == 3
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source_id)
            await pool.execute('DELETE FROM sources WHERE id=$1', source_id)
            await pool.close()
    asyncio.run(scenario())
