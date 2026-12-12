import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock,MagicMock
import httpx
import pytest
from telethon import types
from signalflex.bot_delivery import BotSender,bot_entities
from signalflex.delivery import RetryBeforeSend,PermanentFailure,DeliveryOutcomeUnknown


def test_bot_entity_utf16_offsets_are_preserved():
    assert bot_entities([types.MessageEntityBold(3,5),types.MessageEntityTextUrl(9,4,'https://example.test')])==[
        {'type':'bold','offset':3,'length':5},{'type':'text_link','offset':9,'length':4,'url':'https://example.test'}]


def test_bot_text_is_sent_by_verified_bot_identity():
    async def scenario():
        bot=BotSender('secret',42)
        bot.request=AsyncMock(side_effect=[{'id':42,'is_bot':True},{'message_id':9,'from':{'id':42,'is_bot':True}}])
        await bot.verify()
        assert (await bot.send_message(-100,'😀 text',formatting_entities=[types.MessageEntityBold(3,4)])).id==9
        method,payload=bot.request.await_args.args
        assert method=='sendMessage' and payload['chat_id']==-100
        assert payload['entities']==[{'type':'bold','offset':3,'length':4}]
        assert 'parse_mode' not in payload
    asyncio.run(scenario())


def test_bot_document_album_uploads_exact_bytes_and_captions(tmp_path):
    async def scenario():
        paths=[tmp_path/'a.png',tmp_path/'b.png']
        for i,path in enumerate(paths): path.write_bytes(b'exact-image-'+bytes([i]))
        bot=BotSender('secret',42)
        async def request(method,payload,files,**kwargs):
            assert method=='sendMediaGroup'
            assert [entry[1].read() for entry in files.values()]==[p.read_bytes() for p in paths]
            media=json.loads(payload['media'])
            assert [x['caption'] for x in media]==['first','second']
            assert all(x['type']=='document' for x in media)
            return [{'message_id':10+i,'from':{'id':42,'is_bot':True}} for i in range(2)]
        bot.request=request
        receipts=await bot.send_file(-100,[str(p) for p in paths],caption=['first','second'],formatting_entities=[[],[]])
        assert [r.id for r in receipts]==[10,11]
    asyncio.run(scenario())


@pytest.mark.parametrize('code,error',[(429,RetryBeforeSend),(403,RetryBeforeSend),(500,DeliveryOutcomeUnknown)])
def test_bot_api_failures_do_not_expose_tokens(monkeypatch,code,error):
    from signalflex import bot_delivery
    async def scenario():
        client=MagicMock();client.__aenter__.return_value=client
        client.post=AsyncMock(return_value=httpx.Response(code,json={'ok':False,'error_code':code,'parameters':{'retry_after':75}}))
        monkeypatch.setattr(bot_delivery.httpx,'AsyncClient',lambda **kw:client)
        with pytest.raises(error) as exc:
            await BotSender('never-log-this',42).request('sendMessage',{'text':'hello'},sending=True)
        assert 'never-log-this' not in str(exc.value)
        if code==429: assert exc.value.delay_seconds==75
    asyncio.run(scenario())


def test_bot_send_timeout_is_ambiguous_never_safe_retry(monkeypatch):
    from signalflex import bot_delivery
    async def scenario():
        client=MagicMock();client.__aenter__.return_value=client
        client.post=AsyncMock(side_effect=httpx.ReadTimeout('secret token URL'))
        monkeypatch.setattr(bot_delivery.httpx,'AsyncClient',lambda **kw:client)
        with pytest.raises(DeliveryOutcomeUnknown) as exc:
            await BotSender('never-log-this',42).request('sendMessage',{},sending=True)
        assert 'secret' not in str(exc.value)
    asyncio.run(scenario())


def test_bot_identity_mismatch_blocks_sending():
    async def scenario():
        bot=BotSender('secret',42)
        bot.request=AsyncMock(return_value={'id':99,'is_bot':True})
        with pytest.raises(RetryBeforeSend): await bot.verify()
        assert bot.request.await_count==1
    asyncio.run(scenario())


def test_http_bot_api_multipart_preserves_original_bytes_and_only_bot_endpoints(monkeypatch,tmp_path):
    from signalflex import bot_delivery
    original_client=httpx.AsyncClient
    sent=[]
    raw=b'EXACT_ORIGINAL_IMAGE\x00\xff'
    path=tmp_path/'chart.png';path.write_bytes(raw)
    async def handler(request):
        assert request.url.host=='api.telegram.org'
        method=request.url.path.rsplit('/',1)[-1]
        sent.append(method)
        if method=='getMe': return httpx.Response(200,json={'ok':True,'result':{'id':42,'is_bot':True}})
        assert method=='sendDocument'
        body=await request.aread()
        assert raw in body
        assert b'caption_entities' in body and b'"offset": 3' in body and b'"type": "bold"' in body
        assert b'chat_id' in body and b'-123' in body
        return httpx.Response(200,json={'ok':True,'result':{'message_id':99,'from':{'id':42,'is_bot':True}}})
    monkeypatch.setattr(bot_delivery.httpx,'AsyncClient',lambda **kwargs:original_client(transport=httpx.MockTransport(handler),**kwargs))
    async def scenario():
        bot=await BotSender('test-token',42).verify()
        receipt=await bot.send_file(-123,str(path),caption='😀 chart',formatting_entities=[types.MessageEntityBold(3,5)])
        assert receipt.id==99
    asyncio.run(scenario())
    assert sent==['getMe','sendDocument']


@pytest.mark.parametrize('kind',['text','document','album'])
def test_edited_reply_payload_requires_original_message(kind,tmp_path):
    async def run():
        bot=BotSender('secret',42)
        receipt={'message_id':201,'from':{'id':42,'is_bot':True}}
        bot.request=AsyncMock(return_value=[receipt,dict(receipt,message_id=202)] if kind=='album' else receipt)
        if kind=='text':
            await bot.send_message(-2,'Edited',formatting_entities=[],reply_to=101,message_thread_id=77)
        else:
            path=tmp_path/'image.png';path.write_bytes(b'exact-image')
            if kind=='album':await bot.send_file(-2,[str(path),str(path)],caption=['Edited','caption'],formatting_entities=[[],[]],reply_to=101,message_thread_id=77)
            else:await bot.send_file(-2,str(path),caption='Edited',formatting_entities=[],reply_to=101,message_thread_id=77)
        method,payload=bot.request.await_args.args[:2]
        assert payload['message_thread_id']==77
        reply=payload['reply_parameters']
        if isinstance(reply,str):reply=json.loads(reply)
        assert reply=={'message_id':101,'allow_sending_without_reply':False}
        assert method=={'text':'sendMessage','document':'sendDocument','album':'sendMediaGroup'}[kind]
    asyncio.run(run())
