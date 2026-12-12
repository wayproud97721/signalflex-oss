"""Isolated copies, native media, revision refresh and bounded fan-out."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import asyncpg
import pytest
from telethon import types

from signalflex.delivery import DeliverySkipped, IncompleteFailure, MediaChanged, run_worker
from signalflex.media import media_reference
from signalflex.outbox import PostgresDeliveryStore
from tests.test_delivery_format import album
from tests.test_direct_transport import document, poll, JOB
from tests.test_media import bot_only_mock, message, setup_transport  # noqa: F401


def sample(kind):
    if kind == 'album':
        return album(['first', '', 'last'])
    if kind == 'poll':
        return [poll()], None
    if kind == 'sticker':
        item = document('image/webp', [types.DocumentAttributeSticker('', types.InputStickerSetEmpty())])
        item.message, item.entities = '', []
    elif kind in ('document', 'video'):
        item = document('video/mp4' if kind == 'video' else 'application/pdf')
    else:
        item = message()
        if kind == 'text':
            item.photo = item.media = None
    return [item], None


def direct(kind, secondary):
    originals, ref = sample(kind)
    transport, client = setup_transport(originals[0], ref)
    row = transport.pool.fetchrow.return_value
    row['mapped'] = True
    if secondary:
        row['media_allowed'] = ['text','photo','document','video','poll','sticker']
    client.get_messages.return_value = originals
    client.send_poll = AsyncMock(return_value=SimpleNamespace(id=71))
    client.send_sticker = AsyncMock(return_value=SimpleNamespace(id=72))
    client.send_message = AsyncMock(return_value=SimpleNamespace(id=73))
    client.send_file.return_value = [SimpleNamespace(id=81+i) for i in range(len(originals))]

    async def download(item, *, file, progress_callback):
        path = Path(file)
        if path.is_dir():
            path = path / 'sample.webp'
        path.write_bytes(bytes([item.id]))
        return str(path)

    client.download_media = download
    return transport, client, originals


@pytest.mark.parametrize('secondary', [False, True])
@pytest.mark.parametrize('kind', ['text','photo','album','video','document','sticker','poll'])
def test_mapped_direct_content_has_no_added_words_or_entity_shift(monkeypatch, secondary, kind):
    monkeypatch.setattr('signalflex.routing.assert_route', AsyncMock(return_value={'full_content': True}))
    job = dict(JOB, routing_id=2, destination_peer_id=-3) if secondary else JOB
    for source in (1, 2):
        transport, client, originals = direct(kind, secondary)
        transport.pool.fetchrow.return_value['source_id'] = source
        asyncio.run(transport.send(job))
        methods = [client.send_message, client.send_file, client.send_sticker, client.send_poll]
        assert sum(m.await_count for m in methods) == 1
        sent = next(m.await_args for m in methods if m.await_count)
        assert sent.args[0] == job['destination_peer_id']
        if kind == 'sticker':
            client.send_sticker.assert_awaited_once()
        elif kind == 'poll':
            client.send_poll.assert_awaited_once()
            assert sent.args[1].poll.question.text == 'Session?'
        elif kind == 'album':
            assert sent.kwargs['caption'] == ['first', '', 'last'] and len(sent.args[1]) == 3
        else:
            content = sent.args[1] if kind == 'text' else sent.kwargs['caption']
            assert content == originals[0].message
            assert sent.kwargs['formatting_entities'] == originals[0].entities
            if kind != 'text':
                assert sent.kwargs['media_types'] == [kind]


def test_restricted_source_cannot_enter_direct_lane():
    transport, client, _ = direct('photo', False)
    transport.pool.fetchrow.return_value['copying_restricted'] = True
    with pytest.raises(DeliverySkipped):
        asyncio.run(transport.send(JOB))
    client.get_messages.assert_not_awaited()
    client.send_file.assert_not_awaited()


@pytest.mark.parametrize('guard', ['ttl', 'noforwards', 'wrong_peer', 'wrong_id', 'changed_group'])
def test_new_media_never_weakens_capture_permissions(guard):
    transport, client, items = direct('photo', False)
    item = items[0]
    item.photo.id += 1
    if guard == 'ttl':
        item.media.ttl_seconds = 1
    if guard == 'noforwards':
        item.noforwards = True
    if guard == 'wrong_peer':
        item.peer_id = types.PeerChat(987)
    if guard == 'wrong_id':
        item.id += 1
    if guard == 'changed_group':
        item.grouped_id = 12
    with pytest.raises(IncompleteFailure) as error:
        asyncio.run(transport.send(JOB))
    assert not isinstance(error.value, MediaChanged)
    client.send_file.assert_not_awaited()


def test_refresh_requeues_only_before_any_send_and_uploads_current_version_once():
    async def scenario():
        transport, client, items = direct('photo', False)
        row = transport.pool.fetchrow.return_value
        row['media_reference'] = json.dumps({'kind':'unsupported', 'id':None, 'grouped_id':None})
        items[0].message = 'Updated caption'
        items[0].entities = []
        done = asyncio.Event()
        async def refresh(job, exc):
            client.send_file.assert_not_awaited()
            row['text'], row['entities_json'], row['media_reference'], _ = exc.snapshot
            assert row['media_reference'] == media_reference(items[0])
        async def claim():
            if done.is_set():
                await asyncio.Event().wait()
            return JOB
        store = SimpleNamespace(refresh_media=AsyncMock(side_effect=refresh), claim=claim,
                                delivered=AsyncMock(side_effect=lambda *args: done.set()))
        worker = asyncio.create_task(run_worker(store, transport))
        await asyncio.wait_for(done.wait(), 2)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        store.refresh_media.assert_awaited_once()
        store.delivered.assert_awaited_once()
        client.send_file.assert_awaited_once()
        assert client.send_file.await_args.kwargs['caption'] == 'Updated caption'
    asyncio.run(scenario())


@pytest.mark.parametrize('slow_lane', [0, 1])
def test_slow_or_failing_group_does_not_block_another(slow_lane):
    async def scenario():
        entered, done = asyncio.Event(), asyncio.Event()
        async def send(job):
            if job['lane'] == slow_lane:
                entered.set()
                await asyncio.Event().wait()
            await entered.wait()
            return 123
        lanes = []
        for lane in range(2):
            states = [dict(JOB, lane=lane)]
            async def claim(queue=states):
                return queue.pop() if queue else None
            lanes.append(SimpleNamespace(claim=claim, delivered=AsyncMock(side_effect=lambda *args: done.set()),
                                         uncertain=AsyncMock()))
        worker = asyncio.create_task(run_worker(SimpleNamespace(parallel=True, lanes=lambda: lanes),
                                                SimpleNamespace(send=send), asyncio.Event()))
        await asyncio.wait_for(done.wait(), 1)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        lanes[1 - slow_lane].delivered.assert_awaited_once()
        lanes[slow_lane].uncertain.assert_awaited_once()
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_refresh_is_atomic_and_stale_worker_cannot_requeue_success(monkeypatch):
    async def scenario():
        from signalflex.migrate import migrate
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            @asynccontextmanager
            async def acquire():
                yield conn
            pool = SimpleNamespace(acquire=acquire)
            store = PostgresDeliveryStore(pool)
            peer = -int(uuid.uuid4().hex[:10], 16)
            source = await conn.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES($1,'Sample') RETURNING id", peer)
            mid = await conn.fetchval("""INSERT INTO messages(source_id,telegram_message_id,posted_at,text)
                VALUES($1,1,now(),'original') RETURNING id""", source)
            job = await conn.fetchrow("""INSERT INTO deliveries(message_id,destination_peer_id,status,claimed_at)
                VALUES($1,$2,'sending',now()) RETURNING *""", mid, peer-1)
            refresh = MediaChanged(1, ('current', '[]', media_reference(message()), datetime.now(timezone.utc)))
            await store.refresh_media(job, refresh)
            assert await conn.fetchval("SELECT revision FROM messages WHERE id=$1", mid) == 2
            assert await conn.fetchval("SELECT text FROM messages WHERE id=$1", mid) == 'current'
            assert await conn.fetchval("SELECT status FROM deliveries WHERE id=$1", job['id']) == 'pending'
            await conn.execute("""UPDATE deliveries SET status='delivered', delivered_at=now(),
                destination_message_id=5 WHERE id=$1""", job['id'])
            await store.refresh_media(job, refresh)
            assert await conn.fetchval("SELECT status FROM deliveries WHERE id=$1", job['id']) == 'delivered'
            assert await conn.fetchval("SELECT count(*) FROM edit_jobs WHERE message_id=$1", mid) == 0
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(scenario())


async def mixed_minute(spacing=1.2):
    """Fifty captures in sixty seconds, with local fake Telegram endpoints only."""
    from collections import defaultdict
    from unittest.mock import patch
    import time
    kinds = ('text', 'photo', 'poll', 'album', 'video', 'document', 'sticker')
    queues = [[], []]
    received = {}
    timings = defaultdict(list)
    wake, finished = asyncio.Event(), asyncio.Event()
    async def delivered(job, receipt):
        key = (job['lane'], job['id'])
        assert key not in received and receipt
        received[key] = receipt
        timings[job['kind']].append(time.monotonic()-job['start'])
        if len(received)==100:
            finished.set()
    lanes = []
    for q in queues:
        async def claim(queue=q):
            return queue.pop(0) if queue else None
        lanes.append(SimpleNamespace(claim=claim, delivered=delivered))

    async def send(job):
        transport, client, _ = direct(job['kind'], job['lane'])
        # Local files, with a simulated 100 ms / 150 ms per-bot send.
        await asyncio.sleep(0.1 + job['lane'] * 0.05)
        return await transport.send(job)

    async def verified(pool):
        return pool.bot
    with patch('signalflex.transport.verified_bot', verified), patch(
            'signalflex.transport.configured_thread', AsyncMock(return_value=None)), patch(
            'signalflex.routing.assert_route', AsyncMock(return_value={'full_content':True})):
        worker = asyncio.create_task(run_worker(SimpleNamespace(parallel=True, lanes=lambda: lanes),
                                                SimpleNamespace(send=send), wake))
        try:
            start = time.monotonic()
            for i in range(50):
                await asyncio.sleep(max(0, start+i*spacing-time.monotonic()))
                kind = kinds[i % len(kinds)]
                captured = time.monotonic()
                if kind == 'album':
                    await asyncio.sleep(0.5)
                for lane, q in enumerate(queues):
                    q.append(dict(JOB, id=i+1, message_id=i+1, lane=lane, kind=kind, start=captured,
                                  destination_peer_id=-2-lane, routing_id=2 if lane else None))
                wake.set()
            await asyncio.wait_for(finished.wait(), 5)
            assert not any(queues) and len(received)==100 and not worker.done()
            print('elapsed',round(time.monotonic()-start,3),'receipts',len(received))
            import math
            for name, values in [('all', sum(timings.values(), [])), *timings.items()]:
                print(name, 'p95', round(sorted(values)[math.ceil(.95*len(values))-1], 3),
                      'max', round(max(values),3))
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


if __name__ == '__main__':
    asyncio.run(mixed_minute())
