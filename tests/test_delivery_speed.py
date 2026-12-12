"""Latency and flood-limit behaviour of the delivery path (no network, no database)."""
import asyncio
import json
import time
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from telethon import types

from signalflex import bot_delivery
from signalflex.bot_delivery import BotSender, verified_bot
from signalflex.collector import Collector
from signalflex.delivery import FloodWait, run_worker
from signalflex.edit_worker import run_edit_worker

PEER = -1001234567890


def test_bot_requests_share_one_keep_alive_client(monkeypatch):
    created = []

    class Client:
        is_closed = False
        def __init__(self, **kw):
            created.append(self)
        async def post(self, url, **kw):
            return httpx.Response(200, json={'ok': True, 'result': {'message_id': 1, 'from': {'id': 42, 'is_bot': True}}})

    monkeypatch.setattr(bot_delivery.httpx, 'AsyncClient', Client)

    async def scenario():
        bot = BotSender('token-a', 42)
        for _ in range(3):
            await bot.send_message(-2, 'hello', formatting_entities=[])
    asyncio.run(scenario())
    assert len(created) == 1


def test_verified_bot_caches_identity_check(monkeypatch):
    calls = []

    async def request(self, method, payload, files=None, *, sending=False):
        calls.append(method)
        return {'id': 42, 'is_bot': True}

    monkeypatch.setattr(BotSender, 'request', request)
    monkeypatch.setattr('signalflex.delivery_bot.delivery_bot_configuration', AsyncMock(return_value={'token': 't', 'id': 42}))

    async def scenario():
        for _ in range(3):
            await verified_bot(None)
    asyncio.run(scenario())
    assert calls == ['getMe']
    # A different token (bot replaced) is verified again.
    monkeypatch.setattr('signalflex.delivery_bot.delivery_bot_configuration', AsyncMock(return_value={'token': 'u', 'id': 42}))
    asyncio.run(scenario())
    assert calls == ['getMe', 'getMe']


def test_429_pauses_every_later_bot_send_without_contacting_telegram(monkeypatch):
    posts = []

    class Client:
        is_closed = False
        def __init__(self, **kw):
            pass
        async def post(self, url, **kw):
            posts.append(url)
            return httpx.Response(429, json={'ok': False, 'error_code': 429, 'parameters': {'retry_after': 30}})

    monkeypatch.setattr(bot_delivery.httpx, 'AsyncClient', Client)

    async def scenario():
        bot = BotSender('token-b', 42)
        with pytest.raises(FloodWait) as first:
            await bot.send_message(-2, 'one', formatting_entities=[])
        with pytest.raises(FloodWait) as second:
            await bot.send_message(-2, 'two', formatting_entities=[])
        return first.value.delay_seconds, second.value.delay_seconds
    first, second = asyncio.run(scenario())
    assert len(posts) == 1 and first == 30 and 28 <= second <= 30


def test_flood_wait_keeps_queue_position_and_attempts_then_pauses_worker():
    async def scenario():
        jobs = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
        claimed, released, delivered = [], [], []

        class Store:
            async def claim(self):
                if not jobs:
                    return None
                job = jobs.pop(0)
                claimed.append((job.id, time.monotonic()))
                return job
            async def release_flood(self, job):
                released.append(job.id)
                jobs.insert(0, job)
            async def delivered(self, job, destination_id):
                delivered.append(job.id)
            async def retry(self, job, delay):
                raise AssertionError('flood wait must not consume a retry attempt')

        attempts = {'n': 0}

        async def send(job):
            attempts['n'] += 1
            if attempts['n'] == 1:
                raise FloodWait(1)
            return 10 + job.id

        task = asyncio.create_task(run_worker(Store(), SimpleNamespace(send=send), asyncio.Event()))
        async with asyncio.timeout(5):
            while len(delivered) < 2:
                await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return claimed, released, delivered

    claimed, released, delivered = asyncio.run(scenario())
    assert released == [1] and delivered == [1, 2]
    # Same job retried first, after the pause; job 2 never jumped ahead.
    assert [c[0] for c in claimed] == [1, 1, 2]
    assert claimed[1][1] - claimed[0][1] >= 0.9


def message(i, *, group=None, age=0.0):
    return SimpleNamespace(id=i, grouped_id=group, date=datetime.now(timezone.utc) - timedelta(seconds=age),
                           peer_id=types.PeerChannel(1234567890), message=f'm{i}', media=None, entities=[])


class History:
    def __init__(self, messages):
        self.messages = messages
        self.calls = []

    async def get_input_entity(self, peer):
        return types.InputPeerChannel(1234567890, 0)

    async def get_messages(self, entity, limit=1, **kw):
        self.calls.append('get_messages')
        return [self.messages[-1]]

    async def iter_messages(self, entity, min_id=0, **kw):
        self.calls.append('iter_messages')
        for m in self.messages:
            if m.id > min_id:
                yield m


class Store:
    def __init__(self, checkpoint):
        self.value = checkpoint
        self.single, self.albums = [], []
    async def checkpoint(self, account, peer):
        return self.value
    async def capture(self, account, peer, message, *, advance):
        self.single.append(message.id)
        return 1
    async def capture_album(self, account, peer, messages):
        self.albums.append([m.id for m in messages])
        return 1


def test_recovery_after_checkpoint_is_one_history_request():
    client = History([message(10), message(11), message(12)])
    store = Store(10)
    asyncio.run(Collector(client, 'a', {PEER}, store, lambda p: None).recover(PEER))
    assert client.calls == ['iter_messages'] and store.single == [11, 12]


def test_album_followed_by_a_message_is_committed_without_settle_wait():
    client = History([message(10), message(11, group=5), message(12, group=5), message(13)])
    store = Store(10)
    collector = Collector(client, 'a', {PEER}, store, lambda p: None)
    asyncio.run(collector.recover(PEER))
    assert store.albums == [[11, 12]] and store.single == [13] and PEER not in collector.settle_retry


def test_trailing_album_still_waits_to_settle():
    client = History([message(10), message(11, group=5, age=0.2), message(12, group=5, age=0.2)])
    store = Store(10)
    collector = Collector(client, 'a', {PEER}, store, lambda p: None)
    asyncio.run(collector.recover(PEER))
    assert store.albums == [] and 0 < collector.settle_retry[PEER] <= 2


def test_reconciliation_fetches_in_one_request_and_refetches_only_edited():
    async def scenario():
        rows = [{'id': i, 'telegram_message_id': i, 'media_reference': None} for i in (3, 2, 1)]
        store = SimpleNamespace(edit_candidates=AsyncMock(return_value=rows), edit=AsyncMock())
        batches = []

        async def get_messages(peer, ids=None):
            if isinstance(ids, list):
                batches.append(ids)
                return [SimpleNamespace(id=i, edit_date=(1 if i == 2 else None)) for i in ids]
            return SimpleNamespace(id=ids, peer_id=types.PeerChannel(1234567890), edit_date=1)

        collector = Collector(SimpleNamespace(get_messages=get_messages), 'a', {PEER}, store, lambda p: None)
        refreshed = []
        original = collector.refresh_edit
        async def refresh(peer, mid, group=None):
            refreshed.append(mid)
            await original(peer, mid, group)
        collector.refresh_edit = refresh
        await collector.reconcile_edits(PEER)
        await collector.reconcile_edits(PEER)   # nothing new: no second re-fetch
        return batches, refreshed
    batches, refreshed = asyncio.run(scenario())
    assert batches == [[3, 2, 1], [3, 2, 1]] and refreshed == [2]


def test_edit_worker_starts_immediately_when_woken():
    async def scenario():
        wake = asyncio.Event()
        ready, done = [], asyncio.get_running_loop().create_future()

        async def process(pool, transport, enabled):
            if ready:
                ready.pop()
                done.set_result(time.monotonic())
                return True
            return False

        import signalflex.edit_worker as edit_worker
        original = edit_worker.process_edit
        edit_worker.process_edit = process
        try:
            task = asyncio.create_task(run_edit_worker(None, None, None, wake))
            await asyncio.sleep(0.05)
            started = time.monotonic()
            ready.append(1)
            wake.set()
            finished = await asyncio.wait_for(done, 1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        finally:
            edit_worker.process_edit = original
        return finished - started
    assert asyncio.run(scenario()) < 0.2


def test_connection_failure_is_a_safe_retry_not_an_uncertain_send(monkeypatch):
    from signalflex.delivery import RetryBeforeSend, DeliveryOutcomeUnknown

    class Client:
        is_closed = False
        def __init__(self, **kw):
            pass
        async def post(self, url, **kw):
            raise httpx.ConnectError('refused')

    monkeypatch.setattr(bot_delivery.httpx, 'AsyncClient', Client)

    async def scenario():
        with pytest.raises(RetryBeforeSend) as exc:
            await BotSender('token-c', 42).send_message(-2, 'hello', formatting_entities=[])
        assert not isinstance(exc.value, DeliveryOutcomeUnknown)
    asyncio.run(scenario())


def test_keep_warm_refreshes_identity_and_connection_only_while_forwarding(monkeypatch):
    calls = []

    async def fake_verified(pool, *, refresh=False):
        calls.append(refresh)

    monkeypatch.setattr(bot_delivery, 'verified_bot', fake_verified)
    monkeypatch.setattr(bot_delivery, 'WARM_INTERVAL_SECONDS', 0.01)
    active = {'on': False}

    async def scenario():
        task = asyncio.create_task(bot_delivery.keep_warm(None, lambda: active['on']))
        await asyncio.sleep(0.05)
        assert calls == []
        active['on'] = True
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(scenario())
    assert calls and all(calls)


def test_refresh_forces_a_new_identity_check(monkeypatch):
    calls = []

    async def request(self, method, payload, files=None, *, sending=False):
        calls.append(method)
        return {'id': 42, 'is_bot': True}

    monkeypatch.setattr(BotSender, 'request', request)
    monkeypatch.setattr('signalflex.delivery_bot.delivery_bot_configuration', AsyncMock(return_value={'token': 't', 'id': 42}))

    async def scenario():
        await verified_bot(None)
        await verified_bot(None, refresh=True)
        await verified_bot(None)
    asyncio.run(scenario())
    assert calls == ['getMe', 'getMe']
