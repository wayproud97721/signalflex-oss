"""Offline RPC-level checks of Direct's Telethon transfer path."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import functions, types
from telethon.sessions import MemorySession

from signalflex.delivery import IncompleteFailure
from signalflex.media import MediaUnavailable, photo_file
from signalflex.runtime import TelegramClient
from tests.test_delivery_format import album
from tests.test_media import bot_only_mock, setup_transport


def original(size, photo_id=10, progressive=False):
    chosen = (types.PhotoSizeProgressive(type='y', w=1280, h=960, sizes=[128, size])
              if progressive else types.PhotoSize(type='y', w=1280, h=960, size=size))
    date = datetime.now(timezone.utc)
    photo = types.Photo(id=photo_id, access_hash=1, file_reference=b'', date=date,
                        sizes=[types.PhotoSize(type='s', w=10, h=10, size=128), chosen], dc_id=1)
    return types.Message(id=1, peer_id=types.PeerChat(1), date=date, message='',
                         media=types.MessageMediaPhoto(photo=photo))


def offline(payloads):
    client = TelegramClient(MemorySession(), 1, 'offline')
    calls = []

    async def read(sender, request, **kwargs):
        assert isinstance(request, functions.upload.GetFileRequest)
        assert request.location.thumb_size == 'y'
        data = payloads[request.location.id]
        calls.append((request.offset, request.limit))
        return SimpleNamespace(bytes=data[request.offset:request.offset + request.limit])

    # No connect() or network. Exercise Telethon's actual rendition selection,
    # offset/limit calculations, progress callback and temporary file writer.
    client._call = read
    return client, calls


@pytest.mark.parametrize('kib,count', [(96, 1), (400, 1), (1100, 3)])
@pytest.mark.parametrize('progressive', [False, True])
def test_authorized_photo_uses_fewer_parts_without_changing_bytes(kib, count, progressive):
    async def run():
        data = bytes(range(256)) * (kib * 4)
        client, calls = offline({10: data})
        async with photo_file(client, original(len(data), progressive=progressive)) as path:
            assert path.read_bytes() == data
        assert not path.exists()
        assert len(calls) == count
        if kib > 128:
            assert calls == [(i * 524288, 524288) for i in range(count)]
    asyncio.run(run())


def test_other_downloads_do_not_use_direct_chunk_override():
    async def run():
        data = bytes(400 * 1024)
        client, calls = offline({10: data})
        item = original(len(data))
        assert await client.download_media(item, file=bytes) == data
        from telethon import utils
        assert calls[0][1] == utils.get_appropriated_part_size(len(data)) * 1024
    asyncio.run(run())


def test_over_budget_or_restricted_photo_rejected_without_download():
    async def run():
        client, calls = offline({})
        item = original(400 * 1024)
        with pytest.raises(MediaUnavailable, match='size limit'):
            async with photo_file(client, item, max_bytes=1024):
                pytest.fail('oversized photo exposed')
        item.noforwards = True
        with pytest.raises(MediaUnavailable, match='restricts'):
            async with photo_file(client, item):
                pytest.fail('protected photo exposed')
        assert calls == []
    asyncio.run(run())


def test_short_member_blocks_album_before_any_upload():
    async def run():
        size = 400 * 1024
        items, reference = album(['caption', ''])
        transport, client = setup_transport(items[0], reference)
        client.get_messages = AsyncMock(return_value=items)
        offline_client, calls = offline({10: bytes(size), 20: bytes(size - 1)})
        directories = []

        async def read(item, *, file, progress_callback):
            directories.append(Path(file))
            return await offline_client.download_media(original(size, item.photo.id), file=file,
                                                        progress_callback=progress_callback)
        client.download_media = read
        with pytest.raises(IncompleteFailure, match='size mismatch'):
            await transport.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2})
        assert len(calls) == 2
        assert all(not directory.exists() for directory in directories)
        client.send_file.assert_not_awaited()
        client.send_message.assert_not_awaited()
    asyncio.run(run())
