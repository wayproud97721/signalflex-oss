import asyncio
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from telethon import types
from signalflex.bot_delivery import BotSender, bot_entities, without_custom_emoji
from signalflex.delivery import PermanentFailure, IncompleteFailure
from signalflex.media import media_reference, sticker_kind
from signalflex.transport import TelegramTransport


@pytest.fixture(autouse=True)
def bot_only_mock(monkeypatch):
    async def verified(pool): return pool.bot
    monkeypatch.setattr('signalflex.transport.verified_bot',verified)
    monkeypatch.setattr('signalflex.transport.configured_thread',AsyncMock(return_value=None))


def sticker_message(mime='application/x-tgsticker',sticker=True,noforwards=False):
    attrs=[types.DocumentAttributeSticker(alt='🚀',stickerset=types.InputStickerSetEmpty())] if sticker else []
    document=SimpleNamespace(id=77,mime_type=mime,attributes=attrs)
    return SimpleNamespace(id=5,peer_id=types.PeerChannel(1),photo=None,document=document,media=SimpleNamespace(document=document),
        grouped_id=None,noforwards=noforwards,message='',entities=[],date=datetime.now(timezone.utc)-timedelta(seconds=3),reply_to=None)


def transport_for(original):
    row={'id':1,'source_id':1,'telegram_peer_id':-1000000000001,'telegram_message_id':original.id,'title':'Room',
        'posted_at':original.date,'text':'','entities_json':'[]','media_reference':media_reference(original)}
    pool=SimpleNamespace(execute=AsyncMock(),fetchrow=AsyncMock(return_value=row),fetch=AsyncMock(return_value=[{'label':'a'}]),
        fetchval=AsyncMock(return_value='-2'))
    downloaded=[]
    async def download(message,*,file,progress_callback):
        path=Path(file)/'sticker_file.bin'   # Telethon may not keep the extension
        path.write_bytes(b'exact-sticker-bytes');downloaded.append(path)
        return str(path)
    collector=SimpleNamespace(get_entity=AsyncMock(return_value=SimpleNamespace(noforwards=False)),
        get_messages=AsyncMock(return_value=original),download_media=download)
    seen={}
    async def send_sticker(destination,path,**kwargs):
        seen.update(path=path,bytes=Path(path).read_bytes(),**kwargs)
        return SimpleNamespace(id=900)
    pool.bot=SimpleNamespace(expected_id=42,send_sticker=send_sticker,send_file=AsyncMock(),send_message=AsyncMock())
    return TelegramTransport(pool,{'a':collector}),pool.bot,seen


@pytest.mark.parametrize('mime,ext',[('application/x-tgsticker','.tgs'),('video/webm','.webm'),('image/webp','.webp')])
def test_sticker_is_sent_as_sticker_alone(mime,ext):
    async def run():
        transport,bot,seen=transport_for(sticker_message(mime))
        assert await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})==900
        assert seen['bytes']==b'exact-sticker-bytes' and Path(seen['path']).suffix==ext
        bot.send_file.assert_not_awaited();bot.send_message.assert_not_awaited()
    asyncio.run(run())


def test_restricted_sticker_is_not_copied():
    async def run():
        transport,bot,seen=transport_for(sticker_message(noforwards=True))
        with pytest.raises(IncompleteFailure): await transport.send({'id':1,'message_id':1,'destination_peer_id':-2})
        assert not seen
    asyncio.run(run())


def test_plain_webp_image_is_not_a_sticker():
    assert sticker_kind(sticker_message('image/webp',sticker=False)) is None
    assert sticker_kind(sticker_message('image/webp'))=='.webp'


def test_custom_emoji_keeps_its_id_and_unknown_entities_are_dropped():
    out=bot_entities([types.MessageEntityCustomEmoji(0,2,document_id=5368324170671202286),types.MessageEntityBankCard(3,4)])
    assert out==[{'type':'custom_emoji','custom_emoji_id':'5368324170671202286','offset':0,'length':2}]


def test_rejected_custom_emoji_is_resent_with_normal_emoji():
    async def run():
        bot=BotSender('secret',42)
        calls=[]
        async def request(method,payload,files=None,**kwargs):
            calls.append(payload)
            if len(calls)==1: raise PermanentFailure('Bot API rejected unsupported request')
            return {'message_id':9,'from':{'id':42,'is_bot':True}}
        bot.request=request
        receipt=await bot.send_message(-100,'🚀 go',formatting_entities=[types.MessageEntityCustomEmoji(0,2,document_id=1),types.MessageEntityBold(3,2)])
        assert receipt.id==9
        assert [e['type'] for e in calls[0]['entities']]==['custom_emoji','bold']
        assert [e['type'] for e in calls[1]['entities']]==['bold']
    asyncio.run(run())


def test_other_rejections_are_not_retried():
    async def run():
        bot=BotSender('secret',42)
        bot.request=AsyncMock(side_effect=PermanentFailure('x'))
        with pytest.raises(PermanentFailure):
            await bot.send_message(-100,'plain',formatting_entities=[types.MessageEntityBold(0,5)])
        assert bot.request.await_count==1
    asyncio.run(run())


def test_strip_handles_captions_and_albums():
    assert without_custom_emoji({'caption_entities':json.dumps([{'type':'bold'}])}) is None
    album=without_custom_emoji({'media':json.dumps([{'caption_entities':[{'type':'custom_emoji'}]}])})
    assert json.loads(album['media'])[0]['caption_entities']==[]


def test_sticker_upload_uses_send_sticker(tmp_path):
    async def run():
        path=tmp_path/'s.tgs';path.write_bytes(b'tgs')
        bot=BotSender('secret',42)
        bot.request=AsyncMock(return_value={'message_id':3,'from':{'id':42,'is_bot':True}})
        assert (await bot.send_sticker(-1,str(path),message_thread_id=7,reply_to=2,allow_missing_reply=True)).id==3
        method,payload,files=bot.request.await_args.args
        assert method=='sendSticker' and payload['sticker']=='attach://file0' and files['file0'][0]=='s.tgs'
        assert payload['message_thread_id']==7
    asyncio.run(run())
