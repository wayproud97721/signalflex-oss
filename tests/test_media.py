import asyncio
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from telethon import types
from signalflex.media import media_reference, native_image, photo_file, MediaUnavailable
from signalflex.transport import TelegramTransport
from signalflex.delivery import PermanentFailure
from signalflex.collector import Collector


def message(mid=1, group=None):
    photo=SimpleNamespace(id=mid*10)
    return SimpleNamespace(id=mid, peer_id=types.PeerChat(1), photo=photo,document=None,media=SimpleNamespace(photo=photo),
        grouped_id=group,noforwards=False,message='😀 **literal**',entities=[types.MessageEntityBold(3,2)],
        date=datetime.now(timezone.utc)-timedelta(seconds=5))


@pytest.fixture(autouse=True)
def bot_only_mock(monkeypatch):
    async def verified(pool): return pool.bot
    monkeypatch.setattr('signalflex.transport.verified_bot',verified)
    monkeypatch.setattr('signalflex.transport.configured_thread',AsyncMock(return_value=None))

class TransportHarness:
    def __init__(self,collector,bot):
        object.__setattr__(self,'collector',collector)
        object.__setattr__(self,'bot',bot)
    def __getattr__(self,key):
        return getattr(self.bot if key.startswith('send_') else self.collector,key)
    def __setattr__(self,key,value):
        setattr(self.bot if key.startswith('send_') else self.collector,key,value)

def setup_transport(original, reference=None):
    row={'id':1,'source_id':1,'telegram_peer_id':-1,'telegram_message_id':original.id,
        'title':'Chart Room','posted_at':original.date,'text':original.message,
        'entities_json':json.dumps([e.to_dict() for e in original.entities]),
        'media_reference':reference if reference is not None else media_reference(original)}
    pool=SimpleNamespace(execute=AsyncMock(),fetchrow=AsyncMock(return_value=row),fetch=AsyncMock(return_value=[{'label':'a'}]),fetchval=AsyncMock(return_value='-2'))
    async def download(message,*,file,progress_callback):
        path=Path(file)/f'original-{message.id}.png'
        path.write_bytes(b'original-image-bytes')
        return str(path)
    collector=SimpleNamespace(get_entity=AsyncMock(return_value=SimpleNamespace(noforwards=False)),
        get_messages=AsyncMock(return_value=original),download_media=download)
    bot=SimpleNamespace(expected_id=42,send_file=AsyncMock(return_value=SimpleNamespace(id=42)),send_message=AsyncMock())
    pool.bot=bot
    return TelegramTransport(pool,{'a':collector}),TransportHarness(collector,bot)



def test_empty_media_is_text_and_real_attachments_are_not_dropped():
    async def run():
        original = message()
        original.photo = None
        original.media = types.MessageMediaEmpty()
        assert media_reference(original) is None
        transport, client = setup_transport(original)
        client.send_message.return_value = SimpleNamespace(id=21)
        assert await transport.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2}) == 21
        assert client.send_message.await_args.args[1].startswith(original.message)
        client.send_file.assert_not_awaited()
        original.media = types.MessageMediaUnsupported()
        transport, client = setup_transport(original)
        with pytest.raises(PermanentFailure, match='Telegram media type Unsupported'):
            await transport.send({'id': 1, 'message_id': 1, 'destination_peer_id': -2})
        client.send_message.assert_not_awaited()
        client.send_file.assert_not_awaited()
    asyncio.run(run())


def test_native_photo_preserves_original_and_caption_entities():
    async def run():
        original=message()
        transport,client=setup_transport(original)
        assert await transport.send({'id':1,'message_id':1,'destination_peer_id':-2}) == 42
        args=client.send_file.await_args
        assert Path(args.args[1]).name=='original-1.png'
        assert not Path(args.args[1]).exists()
        assert args.kwargs['as_photo'] is True
        assert args.kwargs['reply_to'] is None
        assert args.kwargs['caption']=='😀 **literal**\n\nFrom Source: Chart Room'
        assert args.kwargs['parse_mode'] is None
        assert args.kwargs['formatting_entities'][0].offset==3
        client.send_message.assert_not_awaited()
    asyncio.run(run())


def test_image_edit_or_restriction_never_degrades_to_text():
    async def run():
        original=message()
        transport,client=setup_transport(original)
        original.photo.id=999
        with pytest.raises(PermanentFailure,match='changed'):
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        client.send_file.assert_not_awaited()
        client.send_message.assert_not_awaited()
        original.noforwards=True
        with pytest.raises(PermanentFailure,match='restricts'):
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
    asyncio.run(run())


def test_album_is_one_send_and_missing_member_prevents_partial_delivery():
    async def run():
        originals=[message(1,700),message(2,700)]
        members=[{'message_id':m.id,'text':m.message,'entities_json':[e.to_dict() for e in m.entities],
            'posted_at':m.date.isoformat(),'reference':media_reference(m)} for m in originals]
        transport,client=setup_transport(originals[0],json.dumps({'kind':'album','members':members}))
        client.get_messages=AsyncMock(return_value=originals)
        client.send_file=AsyncMock(return_value=[SimpleNamespace(id=42),SimpleNamespace(id=43)])
        assert await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})==[42,43]
        assert client.send_file.await_count==1
        assert [Path(p).name for p in client.send_file.await_args.args[1]]==['original-1.png','original-2.png']
        assert len(client.send_file.await_args.kwargs['formatting_entities'])==2
        client.send_file.reset_mock()
        client.get_messages=AsyncMock(return_value=[originals[0],None])
        with pytest.raises(PermanentFailure,match='not sent partially'):
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        client.send_file.assert_not_awaited()
    asyncio.run(run())


def test_temporary_original_bytes_are_not_modified_and_removed():
    async def run():
        raw=b'original-image-bytes\x00\xff'
        async def download(message,*,file,progress_callback):
            path=Path(file)/'chart.png';path.write_bytes(raw);progress_callback(len(raw),len(raw));return str(path)
        client=SimpleNamespace(download_media=download)
        async with photo_file(client,message()) as path:
            assert path.read_bytes()==raw
        assert not path.exists()
    asyncio.run(run())


def test_first_selection_seeds_tip_without_historical_delivery():
    async def run():
        client=SimpleNamespace(get_input_entity=AsyncMock(return_value=types.InputPeerChat(1)),get_messages=AsyncMock(return_value=[message(900)]))
        store=SimpleNamespace(checkpoint=AsyncMock(return_value=None),initialize=AsyncMock(),capture=AsyncMock())
        await Collector(client,'a',{-1},store).recover(-1)
        store.initialize.assert_awaited_once_with('a',-1,900)
        store.capture.assert_not_awaited()
    asyncio.run(run())


def test_image_document_reused_without_conversion():
    original=message()
    original.photo=None
    original.document=SimpleNamespace(id=88,mime_type='image/png')
    original.media=SimpleNamespace(document=original.document)
    assert native_image(original,media_reference(original)) is original.media
    original.document.mime_type='application/pdf'
    with pytest.raises(MediaUnavailable):
        native_image(original,media_reference(original))


def test_network_failure_before_send_is_retryable_but_after_send_is_unknown():
    from signalflex.delivery import RetryBeforeSend
    async def run():
        transport,client=setup_transport(message())
        client.get_entity.side_effect=TimeoutError()
        with pytest.raises(RetryBeforeSend):
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        client.send_file.assert_not_awaited()
        client.get_entity.side_effect=None
        client.send_file.side_effect=TimeoutError()
        with pytest.raises(TimeoutError):
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
    asyncio.run(run())


def test_album_capture_advances_only_as_complete_group():
    async def run():
        originals=[message(1,700),message(2,700),message(3)]
        async def history(*args,**kwargs):
            for m in originals: yield m
        client=SimpleNamespace(get_input_entity=AsyncMock(return_value=types.InputPeerChat(1)),get_messages=AsyncMock(return_value=[originals[-1]]),iter_messages=history)
        store=SimpleNamespace(checkpoint=AsyncMock(return_value=0),capture=AsyncMock(),capture_album=AsyncMock())
        await Collector(client,'a',{-1},store).recover(-1)
        assert store.capture_album.await_count==1
        assert store.capture.await_count==1
        assert store.capture.await_args.args[2].id==3
    asyncio.run(run())


def test_utf16_chunks_preserve_emoji_and_split_entities():
    from signalflex.transport import chunks
    text = 'a'*1023 + chr(0x1f600) + 'xyz'
    entity = types.MessageEntityBold(1022,5)
    parts = chunks(text,[entity],1024)
    assert ''.join(t for t,e in parts)==text
    assert parts[0][0]=='a'*1023
    assert [(e.offset,e.length) for t,es in parts for e in es]==[(1022,1),(0,4)]
    assert (entity.offset,entity.length)==(1022,5)


def test_caption_overflow_preserves_image_and_all_receipts():
    async def run():
        original=message();original.message='a'*1024;original.entities=[]
        transport,client=setup_transport(original)
        client.send_message.return_value=SimpleNamespace(id=43)
        assert await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})==[42,43]
        assert Path(client.send_file.await_args.args[1]).name=='original-1.png'
        assert client.send_file.await_args.kwargs['caption']==original.message
        assert client.send_message.await_args.args[1]=='\n\nFrom Source: Chart Room'
        transport.pool.execute.assert_any_await("UPDATE deliveries SET expected_message_count=$2,sender_type='bot',sender_id=$3,synced_revision=$4 WHERE id=$1",1,2,42,1)
        assert transport.pool.execute.await_args_list[-1].args[1:] == (1,42,[42,43])
    asyncio.run(run())


def test_second_part_timeout_keeps_known_receipts():
    from signalflex.delivery import DeliveryOutcomeUnknown
    async def run():
        original=message();original.message='a'*1024;original.entities=[]
        transport,client=setup_transport(original);client.send_message.side_effect=TimeoutError()
        with pytest.raises(DeliveryOutcomeUnknown) as caught:
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        assert caught.value.destination_message_ids==(42,)
        assert client.send_file.await_count==1
    asyncio.run(run())


def test_max_text_overflow_preserves_formatting():
    async def run():
        original=message();original.message=chr(0x1f600)*2048;original.entities=[types.MessageEntityItalic(0,4096)]
        transport,client=setup_transport(original,'')
        client.send_message.side_effect=[SimpleNamespace(id=51),SimpleNamespace(id=52)]
        assert await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})==[51,52]
        calls=client.send_message.await_args_list
        assert ''.join(c.args[1] for c in calls)==original.message+'\n\nFrom Source: Chart Room'
        assert calls[0].kwargs['formatting_entities'][0].length==4096
        assert calls[1].kwargs['formatting_entities']==[]
        client.send_file.assert_not_awaited()
    asyncio.run(run())


def test_multipart_progress_is_durable_before_next_send_and_cancellation():
    async def run():
        original=message();original.message='a'*1024;original.entities=[]
        transport,client=setup_transport(original)
        async def cancel(*args,**kwargs):
            persisted=transport.pool.execute.await_args_list[-1]
            assert 'destination_message_ids=$3' in persisted.args[0]
            assert persisted.args[1:]==(1,42,[42])
            raise asyncio.CancelledError()
        client.send_message.side_effect=cancel
        with pytest.raises(asyncio.CancelledError) as caught:
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        assert caught.value.destination_message_ids==(42,)
    asyncio.run(run())


def test_missing_destination_never_substitutes_personal_sender():
    from signalflex.delivery import RetryBeforeSend
    async def scenario():
        transport,client=setup_transport(message())
        transport.pool.fetchval.return_value=None
        with pytest.raises(PermanentFailure):
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        client.send_file.assert_not_awaited()
        client.send_message.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize('phase', ['get_entity', 'get_messages', 'download_media'])
def test_collector_disconnect_retries_before_any_bot_upload(phase):
    from signalflex.delivery import RetryBeforeSend
    async def run():
        transport, client = setup_transport(message())
        async def cancelled_rpc(*args, **kwargs):
            future = asyncio.get_running_loop().create_future()
            future.cancel()  # Telethon disconnect cancels its pending RPC futures.
            await future
        setattr(client, phase, AsyncMock(side_effect=cancelled_rpc))
        with pytest.raises(RetryBeforeSend) as caught:
            await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        assert caught.value.delay_seconds == 5
        assert asyncio.current_task().cancelling() == 0
        client.send_file.assert_not_awaited()
        client.send_message.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('phase', ['get_entity', 'get_messages', 'download_media'])
def test_stalled_source_read_is_bounded_and_never_uploads(monkeypatch, phase):
    from signalflex.delivery import RetryBeforeSend
    monkeypatch.setattr('signalflex.transport.SOURCE_READ_TIMEOUT', 0.01)
    monkeypatch.setattr('signalflex.transport.MEDIA_DOWNLOAD_TIMEOUT', 0.01)
    async def run():
        transport, client = setup_transport(message())
        async def stalled(*args, **kwargs):
            await asyncio.Event().wait()
        setattr(client, phase, AsyncMock(side_effect=stalled))
        with pytest.raises(RetryBeforeSend):
            await asyncio.wait_for(transport.send({'id':1,'message_id':1,'destination_peer_id':-2}), 1)
        client.send_file.assert_not_awaited()
        client.send_message.assert_not_awaited()
    asyncio.run(run())


def test_deliberate_shutdown_during_source_read_is_not_swallowed():
    async def run():
        transport, client = setup_transport(message())
        entered = asyncio.Event()
        async def stalled(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
        client.get_entity.side_effect = stalled
        task = asyncio.create_task(transport.send({'id':1,'message_id':1,'destination_peer_id':-2}))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        client.send_file.assert_not_awaited()
    asyncio.run(run())


def test_album_disconnect_retries_complete_originals_once_after_reconnect():
    from signalflex.delivery import RetryBeforeSend
    async def run():
        originals = [message(1, 700), message(2, 700)]
        members = [{'message_id':m.id,'text':m.message,
                    'entities_json':[e.to_dict() for e in m.entities],
                    'posted_at':m.date.isoformat(),'reference':media_reference(m)} for m in originals]
        transport, client = setup_transport(originals[0], json.dumps({'kind':'album','members':members}))
        client.get_messages = AsyncMock(return_value=originals)
        download = client.download_media
        paths = []
        async def disconnected(m, **kwargs):
            if m.id == 2:
                future = asyncio.get_running_loop().create_future()
                future.cancel()
                await future
            path = await download(m, **kwargs)
            paths.append(Path(path))
            return path
        client.download_media = disconnected
        job = {'id':1,'message_id':1,'destination_peer_id':-2}
        with pytest.raises(RetryBeforeSend):
            await transport.send(job)
        assert paths and all(not path.exists() for path in paths)
        client.send_file.assert_not_awaited()
        client.download_media = download
        client.send_file.return_value = [SimpleNamespace(id=42),SimpleNamespace(id=43)]
        assert await transport.send(job) == [42,43]
        client.send_file.assert_awaited_once()
        assert len(client.send_file.call_args.args[1]) == 2
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['text', 'image', 'album', 'empty'])
def test_secondary_sends_only_verbatim_text_and_captions(monkeypatch, kind):
    from signalflex.delivery import DeliverySkipped
    monkeypatch.setattr('signalflex.routing.assert_route', AsyncMock(return_value={'full_content': False}))
    async def run():
        original=message()
        original.message = '' if kind == 'empty' else '😀 **literal**'
        transport,client=setup_transport(original,'' if kind == 'text' else None)
        client.download_media=AsyncMock(side_effect=AssertionError('No secondary media download'))
        client.send_message=AsyncMock(side_effect=[SimpleNamespace(id=901),SimpleNamespace(id=902)])
        if kind == 'album':
            second=message(2,700);second.message='Second caption';second.entities=[]
            members=[{'message_id':m.id,'text':m.message,'entities_json':[e.to_dict() for e in m.entities],
                'reference':media_reference(m),'posted_at':m.date.isoformat()} for m in [original,second]]
            transport.pool.fetchrow.return_value['media_reference']=json.dumps({'kind':'album','members':members})
            client.get_messages=AsyncMock(return_value=[original,second])
        job={'id':1,'message_id':1,'destination_peer_id':-3,'routing_id':1}
        if kind == 'empty':
            with pytest.raises(DeliverySkipped): await transport.send(job)
            client.send_message.assert_not_awaited()
        else:
            result=await transport.send(job)
            assert result == ([901,902] if kind == 'album' else 901)
            assert [c.args[1] for c in client.send_message.await_args_list] == (
                ['😀 **literal**','Second caption'] if kind == 'album' else ['😀 **literal**'])
            assert client.send_message.await_args_list[0].kwargs['formatting_entities'][0].offset==3
        client.download_media.assert_not_awaited();client.send_file.assert_not_awaited()
    asyncio.run(run())


def test_full_content_secondary_sends_the_original_image(monkeypatch):
    monkeypatch.setattr('signalflex.routing.assert_route', AsyncMock(return_value={'full_content': True}))
    async def run():
        original=message()
        transport,client=setup_transport(original,None)
        client.send_file.return_value=SimpleNamespace(id=77)
        result=await transport.send({'id':1,'message_id':1,'destination_peer_id':-3,'routing_id':1})
        assert result==77
        client.send_file.assert_awaited_once()
        assert client.send_file.await_args.args[0]==-3
    asyncio.run(run())
