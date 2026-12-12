"""Delivered signals look like the source: inline photos, one caption, reply links."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import types

from signalflex.bot_delivery import BotSender
from signalflex.media import media_reference
from tests.test_media import message, setup_transport, bot_only_mock  # noqa: F401


def album(texts, reply=None):
    originals = [message(i + 1, 700) for i in range(len(texts))]
    for m, text in zip(originals, texts):
        m.message, m.entities = text, []
        m.reply_to = reply
    members = [{'message_id': m.id, 'text': m.message, 'entities_json': [],
                'posted_at': m.date.isoformat(), 'reference': media_reference(m)} for m in originals]
    return originals, json.dumps({'kind': 'album', 'members': members})


def test_album_caption_and_attribution_appear_once():
    async def run():
        originals, reference = album(['', 'SAME ACCOUNT RESULTS'])
        transport, client = setup_transport(originals[0], reference)
        client.get_messages = AsyncMock(return_value=originals)
        client.send_file = AsyncMock(return_value=[SimpleNamespace(id=42), SimpleNamespace(id=43)])
        await transport.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2})
        kwargs = client.send_file.await_args.kwargs
        assert kwargs['caption'] == ['', 'SAME ACCOUNT RESULTS\n\nFrom Source: Chart Room']
        assert kwargs['as_photo'] is True
    asyncio.run(run())


def test_uncaptioned_album_gets_one_attribution_on_first_item():
    async def run():
        originals, reference = album(['', ''])
        transport, client = setup_transport(originals[0], reference)
        client.get_messages = AsyncMock(return_value=originals)
        client.send_file = AsyncMock(return_value=[SimpleNamespace(id=42), SimpleNamespace(id=43)])
        await transport.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2})
        assert client.send_file.await_args.kwargs['caption'] == ['\n\nFrom Source: Chart Room', '']
    asyncio.run(run())


def test_reply_to_a_delivered_parent_is_kept():
    async def run():
        header = types.MessageReplyHeader(reply_to_msg_id=9)
        originals, reference = album(['', 'results'], reply=header)
        transport, client = setup_transport(originals[0], reference)
        client.get_messages = AsyncMock(return_value=originals)
        client.send_file = AsyncMock(return_value=[SimpleNamespace(id=42), SimpleNamespace(id=43)])

        async def fetchval(query, *args):
            if 'FROM messages m' in query:
                assert args[2] == 9
                return 555
            return '-2'
        transport.pool.fetchval = fetchval
        await transport.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2})
        kwargs = client.send_file.await_args.kwargs
        assert kwargs['reply_to'] == 555
        assert kwargs['allow_missing_reply'] is True
    asyncio.run(run())


def test_text_signal_reply_link_when_parent_delivered():
    async def run():
        original = message()
        original.photo, original.media = None, None
        original.reply_to = types.MessageReplyHeader(reply_to_msg_id=9)
        transport, client = setup_transport(original, '')
        transport.pool.fetchrow.return_value['media_reference'] = None
        client.send_message = AsyncMock(return_value=SimpleNamespace(id=77))

        async def fetchval(query, *args):
            return 555 if 'FROM messages m' in query else '-2'
        transport.pool.fetchval = fetchval
        assert await transport.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2}) == 77
        assert client.send_message.await_args.kwargs['reply_to'] == 555
    asyncio.run(run())


def bot_with_capture(tmp_path, count):
    paths = []
    for i in range(count):
        path = tmp_path / f'photo{i}.jpg'
        path.write_bytes(b'jpeg')
        paths.append(str(path))
    sender = BotSender('1:x', 42)
    calls = []

    async def request(method, payload, files=None, *, sending=False):
        calls.append((method, payload))
        item = {'message_id': 100, 'from': {'id': 42, 'is_bot': True}}
        return [dict(item, message_id=100 + i) for i in range(count)] if method == 'sendMediaGroup' else item
    sender.request = request
    return sender, paths, calls


def test_bot_sends_source_photos_inline_as_one_group(tmp_path):
    sender, paths, calls = bot_with_capture(tmp_path, 2)
    asyncio.run(sender.send_file(-2, paths, caption=['', 'x'], formatting_entities=[[], []],
                                 as_photo=True, reply_to=555, allow_missing_reply=True))
    method, payload = calls[0]
    assert method == 'sendMediaGroup'
    assert [m['type'] for m in json.loads(payload['media'])] == ['photo', 'photo']
    assert json.loads(payload['reply_parameters']) == {'message_id': 555, 'allow_sending_without_reply': True}


def test_bot_single_photo_uses_send_photo_and_documents_stay_documents(tmp_path):
    sender, paths, calls = bot_with_capture(tmp_path, 1)
    asyncio.run(sender.send_file(-2, paths[0], caption='x', formatting_entities=[], as_photo=True))
    asyncio.run(sender.send_file(-2, paths[0], caption='x', formatting_entities=[]))
    assert [c[0] for c in calls] == ['sendPhoto', 'sendDocument']
