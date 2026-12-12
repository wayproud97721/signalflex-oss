"""Direct filter selection, Telegram wire payloads and revision safety. No network."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import types

from signalflex.bot_delivery import BotSender
from signalflex.delivery import DeliverySkipped, DeliveryOutcomeUnknown, IncompleteFailure
from signalflex.media import media_reference
from tests.test_edit_transport import setup as setup_edit
from tests.test_media import bot_only_mock, message, setup_transport  # noqa: F401


JOB = {'id': 1, 'message_id': 1, 'destination_peer_id': -2}


def selected(original, allowed, reference=None):
    transport, client = setup_transport(original, reference)
    transport.pool.fetchrow.return_value['media_allowed'] = allowed
    client.send_message.return_value = SimpleNamespace(id=71)
    client.send_sticker = AsyncMock(return_value=SimpleNamespace(id=72))
    return transport, client


def document(mime, attrs=()):
    original = message()
    original.photo = None
    original.document = SimpleNamespace(id=90, mime_type=mime, attributes=attrs, size=10)
    original.media = types.MessageMediaDocument(document=original.document)
    return original


def poll():
    original = message()
    original.message, original.photo, original.entities = '', None, []
    question = types.TextWithEntities('Session?', [])
    options = [types.PollAnswer(types.TextWithEntities(s, []), bytes([i])) for i, s in enumerate(['AM', 'PM'])]
    original.media = types.MessageMediaPoll(
        types.Poll(42, question, options, hash=1),
        types.PollResults(total_voters=10, solution='Private', recent_voters=[types.PeerUser(23)]))
    return original


def test_only_enabled_native_polls_are_delivered_with_no_voter_information():
    original = poll()
    transport, client = selected(original, ['poll'])
    assert json.loads(media_reference(original))['category'] == 'poll'
    original.media.results.total_voters += 1
    bot = BotSender('fake', 42)
    bot.request = AsyncMock(return_value={'message_id': 71, 'from': {'id': 42, 'is_bot': True}})
    transport.pool.bot = bot
    assert asyncio.run(transport.send(JOB)) == 71
    method, payload = bot.request.await_args.args
    assert method == 'sendPoll' and payload['question'] == 'Session?'
    assert [opt['text'] for opt in payload['options']] == ['AM', 'PM']
    assert payload['is_anonymous'] and 'voters' not in str(payload) and 'Private' not in str(payload)
    client.send_message.assert_not_awaited()
    assert transport.pool.fetchrow.await_args.args[1:] == (1, None)
    client.send_file.assert_not_awaited()
    for allowed in ([], ['text'], ['other']):
        transport, client = selected(original, allowed)
        with pytest.raises(DeliverySkipped):
            asyncio.run(transport.send(JOB))
        client.send_message.assert_not_awaited()
    transport, client = selected(original, ['poll'])
    original.media.poll.answers[1].text.text = 'Changed'
    with pytest.raises(IncompleteFailure, match='changed'):
        asyncio.run(transport.send(JOB))
    client.send_message.assert_not_awaited()


def test_dice_result_is_not_rerolled_and_contacts_are_not_copied():
    original = poll()
    original.media = types.MessageMediaDice(3, 'dice')
    assert json.loads(media_reference(original))['category'] == 'dice'
    transport, client = selected(original, ['other'])
    assert asyncio.run(transport.send(JOB)) == 71
    assert client.send_message.await_args.args[1] == 'Dice result: dice 3'
    original.media = types.MessageMediaContact('', '', '', '', 1)
    transport, client = selected(original, ['other'])
    with pytest.raises(IncompleteFailure):
        asyncio.run(transport.send(JOB))
    client.send_message.assert_not_awaited()


@pytest.mark.parametrize('key, mime, attrs, method', [
    ('photo', 'image/png', [], 'sendDocument'),
    ('gif', 'image/gif', [], 'sendAnimation'),
    ('gif', 'video/mp4', [types.DocumentAttributeAnimated()], 'sendAnimation'),
    ('video', 'video/mp4', [], 'sendVideo'),
    ('document', 'application/pdf', [], 'sendDocument'),
    ('audio', 'audio/mpeg', [], 'sendAudio'),
    ('audio', 'audio/ogg', [types.DocumentAttributeAudio(1, voice=True)], 'sendVoice'),
    ('sticker', 'video/webm', [types.DocumentAttributeSticker('', types.InputStickerSetEmpty())], 'sendSticker'),
])
def test_selected_uploads_use_bot_methods_and_never_send_unselected_captions(key, mime, attrs, method):
    original = document(mime, attrs)
    transport, client = selected(original, [key])
    bot = BotSender('fake', 42)
    transport.pool.bot = bot

    async def download(message, *, file, progress_callback):
        path = Path(file)
        if path.is_dir():
            path = path / 'sticker.webm'
        path.write_bytes(b'original')
        return str(path)

    client.download_media = download
    async def request(name, payload, files, *, sending):
        assert sending and method == name
        assert not payload.get('caption')
        assert files['file0'][1].read() == b'original'
        return {'message_id': 123, 'from': {'id': 42, 'is_bot': True}}

    bot.request = request
    assert asyncio.run(transport.send(JOB)) == 123

    # A video sticker or animated video cannot sneak through as a regular video/file.
    transport, client = selected(original, ['text'])
    client.download_media = AsyncMock()
    assert asyncio.run(transport.send(JOB)) == 71
    assert client.send_message.await_args.args[1].startswith(original.message)
    client.download_media.assert_not_awaited()


def test_explicit_filter_overrides_secondary_default_but_not_source_restrictions(monkeypatch):
    monkeypatch.setattr('signalflex.routing.assert_route', AsyncMock(return_value={'full_content': False}))
    original = message()
    transport, client = selected(original, ['photo', 'text'])
    job = {**JOB, 'routing_id': 9}
    assert asyncio.run(transport.send(job)) == 42
    assert transport.pool.fetchrow.await_args.args[1:] == (1, 9)
    assert client.send_file.await_args.kwargs['caption'] == original.message
    for guarded in ('noforwards', 'ttl'):
        original.noforwards = guarded == 'noforwards'
        original.media.ttl_seconds = 2 if guarded == 'ttl' else None
        transport, client = selected(original, ['text'])
        with pytest.raises(IncompleteFailure):
            asyncio.run(transport.send(job))
        client.send_message.assert_not_awaited()


def test_edits_apply_policy_and_reply_to_original_receipt(monkeypatch):
    original = poll()
    transport, bot, collector, row = setup_edit(monkeypatch, media_allowed=['poll'],
        media_reference=media_reference(original), text='')
    collector.get_messages.return_value = [original]
    assert asyncio.run(transport.send(JOB))['destination_message_ids'] == [201]
    assert bot.send_message.await_args.args[1] == 'Edited\n\nPoll (snapshot)\nSession?\n1. AM\n2. PM'
    assert bot.send_message.await_args.kwargs['reply_to'] == 101
    row['media_allowed'] = ['text']
    assert asyncio.run(transport.send(JOB))['skipped']
    bot.send_message.assert_awaited_once()
    row['media_allowed'] = ['poll']
    original.id += 1
    with pytest.raises(IncompleteFailure):
        asyncio.run(transport.send(JOB))


def test_mixed_album_excluded_file_keeps_text_and_does_not_replay_partial_receipts():
    first, second = message(1, 700), document('video/mp4')
    first.message = ''
    second.id, second.grouped_id = 2, 700
    originals = [first, second]
    members = [{'message_id': m.id, 'text': m.message, 'entities_json': [],
                'posted_at': m.date.isoformat(), 'reference': media_reference(m)} for m in originals]
    transport, client = selected(first, ['photo', 'text'], json.dumps({'kind': 'album', 'members': members}))
    client.get_messages.return_value = originals
    client.send_file.return_value = [SimpleNamespace(id=21)]
    client.send_message.side_effect = TimeoutError()
    with pytest.raises(DeliveryOutcomeUnknown) as failure:
        asyncio.run(transport.send(JOB))
    assert failure.value.destination_message_ids == (21,)
    assert client.send_file.await_args.kwargs['media_types'] == ['photo']
    assert client.send_message.await_args.args[1].startswith(second.message)
    assert transport.pool.execute.await_args_list[0].args[2] == 2


def test_hidden_caption_edit_never_duplicates_unchanged_photo(monkeypatch):
    reference = media_reference(message())
    transport, bot, collector, row = setup_edit(monkeypatch, media_allowed=['photo'],
        media_reference=reference, previous_media_reference=reference)
    assert asyncio.run(transport.send(JOB))['skipped']
    collector.get_messages.assert_not_awaited()
    bot.send_file.assert_not_awaited()
    bot.send_message.assert_not_awaited()
