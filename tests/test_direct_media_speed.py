"""Local-only concurrency and completeness checks for direct photo delivery."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import types

from signalflex.collector import Collector, ALBUM_SETTLE_SECONDS
from signalflex.delivery import IncompleteFailure
from tests.test_delivery_format import album
from tests.test_delivery_speed import History, Store, PEER, message as event
from tests.test_media import bot_only_mock, setup_transport, message

JOB = {'id': 1, 'message_id': 1, 'destination_peer_id': -2}


@pytest.mark.parametrize('count', [1, 2, 3, 10])
def test_parallel_reads_and_downloads_preserve_bytes_order_and_receipts(count):
    async def run():
        items, ref = album(['caption'] + [''] * (count - 1)) if count > 1 else ([message()], None)
        transport, client = setup_transport(items[0], ref)
        permission, fetched, all_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
        downloads = []
        received = []

        async def get_entity(peer):
            assert peer == -1
            permission.set()
            await fetched.wait()
            return SimpleNamespace(noforwards=False)

        async def get_messages(peer, ids):
            assert peer == -1 and ids == [item.id for item in items]
            fetched.set()
            await permission.wait()
            return items

        async def download(item, *, file, progress_callback):
            downloads.append(item.id)
            if len(downloads) == count:
                all_started.set()
            await all_started.wait()
            path = Path(file) / 'original.png'
            path.write_bytes(bytes([item.id]))
            return str(path)

        async def upload(dest, files, **kwargs):
            paths = files if isinstance(files, list) else [files]
            received.append([Path(path).read_bytes() for path in paths])
            assert dest == -2
            assert kwargs['caption'].count('') == count - 1 if count > 1 else kwargs['caption'].startswith(items[0].message)
            return [SimpleNamespace(id=100 + i) for i in range(count)]

        client.get_entity, client.get_messages = get_entity, get_messages
        client.download_media, client.send_file = download, upload
        result = await asyncio.wait_for(transport.send(JOB), timeout=3)
        assert received == [[bytes([item.id]) for item in items]]
        assert result == (list(range(100, 100 + count)) if count > 1 else 100)
        client.send_message.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize('restricted', [True, False])
def test_no_bytes_downloaded_for_restricted_or_wrong_source(restricted):
    async def run():
        item = message()
        transport, client = setup_transport(item)
        client.get_entity.return_value.noforwards = restricted
        if not restricted:
            item.peer_id = types.PeerChat(99)
        client.download_media = AsyncMock()
        with pytest.raises(IncompleteFailure, match='restricts' if restricted else 'source mismatch'):
            await transport.send(JOB)
        client.download_media.assert_not_awaited()
        client.send_file.assert_not_awaited()
        client.send_message.assert_not_awaited()

    asyncio.run(run())


def test_rescan_waits_for_late_member_and_reads_back_whole_album(monkeypatch):
    clock = [0.]
    monkeypatch.setattr('signalflex.collector.monotonic', lambda: clock[0])
    async def run():
        history = History([event(i, group=5, age=0.2) for i in (11, 12)])
        store = Store(10)
        collector = Collector(history, 'a', {PEER}, store)
        await collector.recover(PEER)
        assert collector.settle_retry.pop(PEER) > 0 and not store.albums
        clock[0] += ALBUM_SETTLE_SECONDS
        history.messages.append(event(13, group=5))
        await collector.recover(PEER)
        assert collector.settle_retry.pop(PEER) > 0 and not store.albums
        clock[0] += ALBUM_SETTLE_SECONDS
        await collector.recover(PEER)
        assert history.calls == ['iter_messages'] * 3
        assert store.albums == [[11, 12, 13]] and not store.single

    asyncio.run(run())


@pytest.mark.parametrize('count', [3, 10])
def test_album_burst_and_duplicate_hints(monkeypatch, count):
    async def run():
        clock = [0.]
        monkeypatch.setattr('signalflex.collector.monotonic', lambda: clock[0])
        items = [event(i, group=5, age=100) for i in range(11, 11+count)]
        store = Store(10)
        collector = Collector(History(items), 'a', {PEER}, store, lambda peer: None)
        for item in items:
            await collector.on_message(SimpleNamespace(chat_id=PEER, message=item))
        await collector.recover(PEER)
        if count < 10:
            delay = collector.settle_retry[PEER]
            assert not store.albums and 0 < delay < 0.6
            clock[0] += delay
            await collector.on_message(SimpleNamespace(chat_id=PEER, message=items[-1]))
            await collector.recover(PEER)
        assert store.albums == [[item.id for item in items]]
    asyncio.run(run())


def test_slow_album_restart_and_lagging_history(monkeypatch):
    async def run():
        clock = [0.]
        monkeypatch.setattr('signalflex.collector.monotonic', lambda: clock[0])
        history, store = History([event(11, group=5)]), Store(10)
        collector = Collector(history, 'a', {PEER}, store)
        await collector.recover(PEER)
        assert collector.settle_retry[PEER] == 2
        clock[0] += 1.5
        history.messages.append(event(12, group=5))
        await collector.recover(PEER)
        assert collector.settle_retry[PEER] == 2
        collector = Collector(history, 'a', {PEER}, store, lambda peer: None)
        await collector.recover(PEER)
        assert not store.albums and collector.settle_retry[PEER] == 1.0
        clock[0] += 0.4
        last = event(13, group=5)
        await collector.on_message(SimpleNamespace(chat_id=PEER, message=last))
        clock[0] += 3
        history.messages.append(event(14))
        await collector.recover(PEER)
        assert not store.albums and not store.single
        history.messages.insert(2, last)
        await collector.recover(PEER)
        assert store.albums == [[11,12,13]] and store.single == [14]
    asyncio.run(run())


def test_member_visible_during_download_defers_entire_upload():
    from signalflex.delivery import RetryBeforeSend
    async def run():
        items, ref = album(['caption', '', ''])
        transport, client = setup_transport(items[0], ref)
        transport.pool.fetchrow.return_value['telegram_grouped_id'] = 700
        client.get_messages.side_effect = [items, [message(4, 700)]]
        with pytest.raises(RetryBeforeSend):
            await transport.send(JOB)
        client.send_file.assert_not_awaited()
        client.send_message.assert_not_awaited()
    asyncio.run(run())
