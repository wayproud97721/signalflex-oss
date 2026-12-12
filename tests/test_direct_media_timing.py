"""No outbound traffic: use fake Telegram locations and an in-memory HTTP wire."""
import asyncio
import json
import logging
import re
from pathlib import Path
from unittest.mock import AsyncMock

import httpcore
import httpx
import pytest
from telethon import TelegramClient
from telethon.sessions import MemorySession

from signalflex import bot_delivery, direct_timing
from signalflex.delivery import DeliveryOutcomeUnknown
from signalflex.media import CollectorClient, photo_file
from tests.test_direct_photo_download import original
from tests.test_media import setup_transport


@pytest.mark.parametrize('home,photo_dc,expected', [(1, 1, None), (1, 2, 2), (1, 0, None)])
def test_photo_dc_hint_only_for_known_foreign_location(monkeypatch, home, photo_dc, expected):
    async def run():
        session = MemorySession()
        session.set_dc(home, 'offline', 443)
        client = CollectorClient(session, 1, 'offline')
        image = original(110 * 1024)
        image.photo.dc_id = photo_dc

        async def download(location, file, **options):
            assert location.id == image.photo.id
            assert options.get('dc_id') == expected
            Path(file).write_bytes(bytes(110 * 1024))

        monkeypatch.setattr(TelegramClient, 'download_file', download_mock := AsyncMock(side_effect=download))
        async with photo_file(client, image) as path:
            assert path.stat().st_size == 110 * 1024
        download_mock.assert_awaited_once()
    asyncio.run(run())


def test_warmer_does_not_wait_full_refresh_period_on_activation(monkeypatch):
    async def run():
        refreshed = asyncio.Event()

        async def refresh(pool, *, refresh):
            assert refresh
            refreshed.set()

        monkeypatch.setattr(bot_delivery, 'verified_bot', refresh)
        task = asyncio.create_task(bot_delivery.keep_warm(None, lambda: True))
        try:
            await asyncio.wait_for(refreshed.wait(), 1)
            assert bot_delivery.WARM_INTERVAL_SECONDS < bot_delivery.KEEPALIVE_SECONDS
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())


def test_real_httpx_trace_for_direct_upload_and_reuse(monkeypatch, caplog):
    async def run():
        # The first send opens a connection, the second reuses it. No real DNS,
        # sockets, credentials, chat IDs or Telegram messages are involved.
        body = json.dumps({'ok': True, 'result': {'message_id': 42,
            'from': {'id': 7, 'is_bot': True}}}).encode()
        wire = b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n' % len(body) + body
        transport = httpx.AsyncHTTPTransport()
        transport._pool = httpcore.AsyncConnectionPool(network_backend=httpcore.AsyncMockBackend([wire, wire]))
        async with httpx.AsyncClient(transport=transport, trust_env=False) as http:
            monkeypatch.setattr(bot_delivery, 'bot_http', lambda: http)
            sender = bot_delivery.BotSender('offline-only', 7)
            sender.identity_age = 17
            monkeypatch.setattr('signalflex.transport.verified_bot', AsyncMock(return_value=sender))
            monkeypatch.setattr('signalflex.transport.configured_thread', AsyncMock(return_value=None))
            image = original(110 * 1024)
            image.message, image.entities = 'private-caption', []
            delivery, _ = setup_transport(image)
            for _ in range(2):
                assert await delivery.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2}) == 42
                assert direct_timing.current.get() is None
    with caplog.at_level(logging.INFO, logger=direct_timing.log.name):
        asyncio.run(run())
    messages = [r.getMessage() for r in caplog.records if r.name == direct_timing.log.name]
    assert len(messages) == 2
    for entry, count in zip(messages, [1, 0]):
        assert re.fullmatch(r'direct_media files=1 getme_age_s=17 download_ms=\d+ http_setup_ms=\d+ '
                            r'upload_ms=\d+ telegram_response_ms=\d+ attempts=1 tcp_opens=' + str(count), entry)


def test_failed_transport_has_no_fake_response_time_or_retry(monkeypatch, caplog, tmp_path):
    async def run():
        async def fail(request):
            raise httpx.ReadError("sensitive exception")
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as http:
            monkeypatch.setattr(bot_delivery, 'bot_http', lambda: http)
            image = tmp_path / 'private-name.png'
            image.write_bytes(b'synthetic')
            sender = bot_delivery.BotSender('offline-only', 7)
            with pytest.raises(DeliveryOutcomeUnknown):
                with direct_timing.measure_media(1, 0) as timing:
                    timing.downloaded()
                    await sender.send_file(-2, str(image), caption='private-caption', formatting_entities=[])
            assert direct_timing.current.get() is None
    with caplog.at_level(logging.INFO, logger=direct_timing.log.name):
        asyncio.run(run())
    assert 'telegram_response_ms=na attempts=1' in caplog.text
    assert not any(word in caplog.text for word in ['private', 'offline-only', 'sensitive'])
