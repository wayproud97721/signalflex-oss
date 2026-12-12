import asyncio
import os
import uuid
from types import SimpleNamespace

import asyncpg
import pytest
from signalflex import ai_api, ai_engine
from signalflex.migrate import migrate


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_saved_replay_preserves_original_and_deduplicates(monkeypatch):
    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        async def settings(_):
            return {'standardized_output': True, 'standardized_free_only': True}
        monkeypatch.setattr(ai_engine, 'ai_settings', settings)
        old = await pool.fetchval("""INSERT INTO ai_jobs(authorized_confirmed,source_label,input_text,
            image,image_mime,image_sha256,input_sha256,posted_at,status,telegram_message_id)
            VALUES(true,'Gold Signals VIP','UPDATE', $1,'image/png','hash',$2,now(),'delivered',123) RETURNING id""", b'original', uuid.uuid4().hex)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool)),
            state=SimpleNamespace(principal={'id':None}))
        try:
            first, second = await asyncio.gather(ai_api.resend(old, request), ai_api.resend(old, request))
            assert first['id'] == second['id'] != old
            saved = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', old)
            new = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', first['id'])
            assert saved['status'] == 'delivered' and not saved['standardized_output']
            assert new['image'] == b'original' and new['input_text'] == 'UPDATE'
            assert new['posted_at'] == saved['posted_at'] and new['source_label'] == saved['source_label']
            assert new['parent_job_id'] == old and new['root_job_id'] == new['id']
            assert new['source_message_ids'] == [123] and new['revision'] == 1
            assert new['standardized_output'] and new['status'] == 'queued'
            await pool.execute("UPDATE ai_jobs SET status='delivered',original_status='delivered',original_message_ids=ARRAY[999]::bigint[],extraction='{}' WHERE id=$1", new['id'])
            body = ai_api.SavedReplay(replay_key=uuid.uuid4())
            fresh, duplicate = await asyncio.gather(ai_api.resend(new['id'], request, body), ai_api.resend(new['id'], request, body))
            assert fresh['id'] == duplicate['id'] != new['id']
            replay = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', fresh['id'])
            assert replay['image'] == b'original' and replay['input_text'] == 'UPDATE'
            assert replay['root_job_id'] == replay['id'] and replay['revision'] == 1
            assert replay['original_message_ids'] == [] and replay['original_status'] == 'pending'
            assert replay['extraction'] is None and replay['status'] == 'queued'
            assert replay['telegram_message_id'] is None and replay['origin'] == 'owner_upload'
            await pool.execute('DELETE FROM ai_jobs WHERE id=$1', fresh['id'])

        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE parent_job_id=$1 OR id=$1', old)
            await pool.close()
    asyncio.run(run())
