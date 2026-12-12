import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import asyncpg
import pytest
from telethon import types
from telethon import utils
from signalflex import ai_analysis
from signalflex.ai_revisions import enqueue_source_revision
from signalflex.migrate import migrate

pytestmark = pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')


class Client:
    def __init__(self, peer):
        self.peer, self.messages, self.requested_ids = peer, [], []

    async def get_messages(self, peer, limit=None, ids=None):
        assert peer == self.peer
        if ids is not None:
            # Match the real Telethon resolver, which rejects None message IDs.
            for message_id in ids:
                utils.get_input_message(message_id)
            self.requested_ids.append(ids)
            by_id = {message.id: message for message in self.messages}
            return [by_id.get(message_id) for message_id in ids]
        return sorted(self.messages, key=lambda m: -m.id)[:limit]

    async def iter_messages(self, peer, min_id, reverse, limit):
        assert reverse
        for message in sorted(self.messages, key=lambda m: m.id):
            if message.id > min_id:
                yield message

    async def get_entity(self, peer):
        return SimpleNamespace(creator=True)

    async def download_media(self, message, file=bytes):
        return ('image-' + str(message.id)).encode()

    def post(self, message_id, text, *, group=None, photo=False):
        message = SimpleNamespace(id=message_id, message=text, grouped_id=group, edit_date=None,
            date=datetime.now(timezone.utc) - timedelta(seconds=20),
            peer_id=types.PeerChannel(int(str(self.peer)[4:])), photo=object() if photo else None,
            document=None, media=SimpleNamespace(ttl_seconds=None), file=SimpleNamespace(size=20))
        self.messages.append(message)
        return message


def test_new_post_wakes_worker_after_commit_before_edit_scan(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=5)
        peer = -1000000000000 - uuid.uuid4().int % 1000000000
        source = await pool.fetchrow("INSERT INTO sources(title,telegram_peer_id) VALUES('wake-test',$1) RETURNING *", peer)
        client = Client(peer)
        config = {'standardized_output': True, 'standardized_free_only': False}
        wakes = []
        try:
            await ai_analysis.poll_source(pool, client, source, config=config)
            client.post(1, 'New provider text')

            async def edits(*args):
                assert wakes == [True], 'New post must wake before edit network calls'
                # Read from a separate connection: enqueue must already be committed.
                assert await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE source_id=$1', source['id']) == 1
                return 0

            monkeypatch.setattr(ai_analysis, 'poll_source_edits', edits)
            assert await ai_analysis.poll_source(pool, client, source, config=config,
                wake=lambda: wakes.append(True)) == 1
            assert await ai_analysis.poll_source(pool, client, source, config=config,
                wake=lambda: wakes.append(True)) == 0
            assert wakes == [True]
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source['id'])
            await pool.execute('DELETE FROM sources WHERE id=$1', source['id'])
            await pool.close()
    asyncio.run(scenario())


def test_manual_replay_never_enters_source_edit_scan_or_blocks_new_capture(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=5)
        peer = -1000000000000 - uuid.uuid4().int % 1000000000
        source = await pool.fetchrow("INSERT INTO sources(title,telegram_peer_id) VALUES('replay-fence',$1) RETURNING *", peer)
        client = Client(peer)
        config = {'standardized_output': True, 'standardized_free_only': False}
        try:
            await ai_analysis.poll_source(pool, client, source, config=config)
            original = client.post(1, 'BUY entry 3500 SL 3490 TP 3510', photo=True)
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 1
            # This is the saved-replay shape created by /resend in production:
            # attribution points at the source, but Telegram identity is NULL.
            replay = await pool.fetchval("""INSERT INTO ai_jobs(authorized_confirmed,source_id,
                source_label,input_text,input_sha256,source_message_ids,standardized_output,posted_at)
                VALUES(true,$1,'replay-fence','Manual replay',$2,ARRAY[1]::bigint[],true,now()) RETURNING id""",
                source['id'], uuid.uuid4().hex)
            before = dict(await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', replay))
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 0
            original.message = 'BUY entry 3500 SL 3495 TP 3515'
            original.edit_date = datetime.now(timezone.utc)
            client.post(2, 'SELL entry 3500 SL 3510 TP 3490')
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 2
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 0
            assert all(i is not None and i > 0 for ids in client.requested_ids for i in ids)
            assert dict(await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', replay)) == before
            assert await pool.fetchval('SELECT last_message_id FROM ai_source_checkpoints WHERE source_id=$1', source['id']) == 2
            assert await pool.fetchval("SELECT count(*) FROM ai_jobs WHERE source_id=$1 AND origin='restricted_source'", source['id']) == 3
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source['id'])
            await pool.execute('DELETE FROM sources WHERE id=$1', source['id'])
            await pool.close()
    asyncio.run(scenario())


def test_new_standardized_source_and_edit_keep_original_receipt_and_policy(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=5)
        peer = -1000000000000 - uuid.uuid4().int % 1000000000
        source = await pool.fetchrow("INSERT INTO sources(title,telegram_peer_id) VALUES('revision-test',$1) RETURNING *", peer)
        client = Client(peer)
        config = {'standardized_output': True, 'standardized_free_only': False, 'standardized_connection_id': None}
        try:
            client.post(1, 'Historical post')
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 0
            original = client.post(2, '  BUY Entry 3500 SL 3490 TP 3510\n', photo=True)
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 1
            first = await pool.fetchrow('SELECT * FROM ai_jobs WHERE source_id=$1', source['id'])
            assert first['standardized_output'] and not first['standardized_free_only']
            assert first['source_message_ids'] == [2]
            await pool.execute("UPDATE ai_jobs SET status='delivered',destination_message_ids=ARRAY[909]::bigint[] WHERE id=$1", first['id'])
            original.message = '  BUY Entry 3500 SL 3495 TP 3520\n'
            original.edit_date = datetime.now(timezone.utc)
            # Changing the global setting never reinterprets a previously captured job.
            results = await asyncio.gather(*(ai_analysis.poll_source(pool, client, source, config={'standardized_output': False}) for _ in range(2)))
            assert sum(results) == 1
            rows = await pool.fetch('SELECT * FROM ai_jobs WHERE source_id=$1 ORDER BY revision', source['id'])
            assert len(rows) == 2 and rows[1]['revision'] == 2
            assert rows[0]['input_text'] == '  BUY Entry 3500 SL 3490 TP 3510\n'
            assert rows[0]['destination_message_ids'] == [909] and rows[0]['status'] == 'delivered'
            assert rows[1]['input_text'] == original.message and rows[1]['root_job_id'] == first['id']
            assert rows[1]['posted_at'] == first['posted_at'] and rows[1]['source_edited_at'] == original.edit_date
            assert rows[1]['standardized_output'] and not rows[1]['standardized_free_only']
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 0
            legacy = client.post(3, 'Legacy original')
            assert await ai_analysis.poll_source(pool, client, source, config={'standardized_output': False}) == 1
            legacy.message, legacy.edit_date = 'Legacy edit', datetime.now(timezone.utc)
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 0
            assert await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE source_id=$1 AND telegram_message_id=3', source['id']) == 1
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source['id'])
            await pool.execute('DELETE FROM sources WHERE id=$1', source['id'])
            await pool.close()
    asyncio.run(scenario())


def test_album_members_queue_all_images_and_captions_without_review(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=4)
        peer = -1000000000000 - uuid.uuid4().int % 1000000000
        source = await pool.fetchrow("INSERT INTO sources(title,telegram_peer_id) VALUES('bounded-test',$1) RETURNING *", peer)
        client = Client(peer)
        try:
            await ai_analysis.poll_source(pool, client, source, config={'standardized_output': True})
            client.post(1, 'Album caption', group=77, photo=True)
            client.post(2, None, group=77, photo=True)
            third = client.post(3, 'Third image caption', group=77, photo=True)
            config = {'standardized_output': True}
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 3
            album = await pool.fetch('SELECT * FROM ai_jobs WHERE source_id=$1 ORDER BY id', source['id'])
            assert [j['source_message_ids'] for j in album] == [[1], [2], [3]]
            assert [bytes(j['image']) for j in album] == [b'image-1', b'image-2', b'image-3']
            assert [j['input_text'] for j in album] == ['Album caption', None, 'Third image caption']
            assert all(j['status'] == 'queued' and j['original_status'] == 'pending' for j in album)
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 0
            third.message = 'Corrected third caption'
            third.edit_date = datetime.now(timezone.utc)
            assert await ai_analysis.poll_source_edits(pool, client, source) == 1
            edited = await pool.fetchrow('SELECT * FROM ai_jobs WHERE source_id=$1 AND revision=2', source['id'])
            assert edited['root_job_id'] == album[2]['id']
            assert edited['input_text'] == third.message and bytes(edited['image']) == b'image-3'
            assert await ai_analysis.poll_source_edits(pool, client, source) == 0
            now = datetime.now(timezone.utc)
            async with pool.acquire() as conn:
                for message_id in range(10, 65):
                    await enqueue_source_revision(conn, source_id=source['id'], telegram_message_id=message_id,
                        source_label='bounded-test', text='test', image=None, mime=None,
                        posted_at=now if message_id != 10 else now - timedelta(days=2), standardized_output=True)
            assert await ai_analysis.poll_source_edits(pool, client, source) == 0
            assert len(client.requested_ids[-1]) <= 50
            assert 10 not in client.requested_ids[-1] and 1 not in client.requested_ids[-1]
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source['id'])
            await pool.execute('DELETE FROM sources WHERE id=$1', source['id'])
            await pool.close()
    asyncio.run(scenario())


def test_unavailable_expected_image_never_becomes_caption_only_success(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=4)
        peer = -1000000000000 - uuid.uuid4().int % 1000000000
        source = await pool.fetchrow("INSERT INTO sources(title,telegram_peer_id) VALUES('missing-image-test',$1) RETURNING *", peer)
        client = Client(peer)
        config = {'standardized_output': True}
        try:
            await ai_analysis.poll_source(pool, client, source, config=config)
            message = client.post(1, 'Image caption', photo=True)
            original_download = client.download_media

            async def unavailable(*args, **kwargs):
                return None

            client.download_media = unavailable
            with pytest.raises(ai_analysis.SourceImageUnavailable):
                await ai_analysis.poll_source(pool, client, source, config=config)
            assert await pool.fetchval('SELECT last_message_id FROM ai_source_checkpoints WHERE source_id=$1', source['id']) == 0
            assert await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE source_id=$1', source['id']) == 0
            client.download_media = original_download
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 1
            message.message, message.edit_date = 'Edited image caption', datetime.now(timezone.utc)
            client.download_media = unavailable
            with pytest.raises(ai_analysis.SourceImageUnavailable):
                await ai_analysis.poll_source(pool, client, source, config=config)
            assert await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE source_id=$1', source['id']) == 1
            assert await pool.fetchval('SELECT input_text FROM ai_jobs WHERE source_id=$1', source['id']) == 'Image caption'
            client.download_media = original_download
            message.message = 'x' * 8001
            with pytest.raises(ai_analysis.SourceTextTooLong):
                await ai_analysis.poll_source(pool, client, source, config=config)
            message.message = 'Image caption'
            client.post(2, 'x' * 8001)
            with pytest.raises(ai_analysis.SourceTextTooLong):
                await ai_analysis.poll_source(pool, client, source, config=config)
            assert await pool.fetchval('SELECT last_message_id FROM ai_source_checkpoints WHERE source_id=$1', source['id']) == 1
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source['id'])
            await pool.execute('DELETE FROM sources WHERE id=$1', source['id'])
            await pool.close()
    asyncio.run(scenario())
