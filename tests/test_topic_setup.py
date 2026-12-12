import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from signalflex import delivery_bot as bot
from signalflex.onboarding import Destination,topic_request

def test_topic_input_and_binding_are_strict():
    for value in (0,-1,True,'12'):
        with pytest.raises(ValidationError):Destination(account_id=1,peer_id='-1001',thread_id=value)
    assert Destination(account_id=1,peer_id='-1001',thread_id=12).thread_id==12
    assert bot.route_binding(42,-1001)=={'bot_id':42,'peer_id':-1001}
    assert bot.route_binding(42,-1001,12)['thread_id']==12

def test_installed_telethon_topic_requests():
    assert topic_request('GetForumTopicsByIDRequest',None,topics=[12]).topics==[12]
    assert topic_request('GetForumTopicsRequest',None,offset_date=None,offset_id=0,offset_topic=0,limit=100).limit==100

@pytest.mark.parametrize('forum,thread,closed,member,allowed',[
    (True,None,False,{'status':'administrator'},False),
    (False,12,False,{'status':'administrator'},False),
    (True,12,False,{'status':'administrator'},True),
    (True,12,True,{'status':'administrator'},False),
    (True,12,True,{'status':'administrator','can_manage_topics':True},True),
    (True,12,True,{'status':'member'},False),
])
def test_forum_permissions_fail_closed(monkeypatch,forum,thread,closed,member,allowed):
    fake=AsyncMock(side_effect=[{'id':42,'is_bot':True},{'id':-1001,'type':'supergroup','is_forum':forum},member])
    monkeypatch.setattr(bot,'bot_request',fake)
    call=bot.verify_destination({'id':42,'token':'test'},-1001,thread,closed=closed)
    if allowed:asyncio.run(call)
    else:
        with pytest.raises(HTTPException):asyncio.run(call)
    assert all(c.args[1] not in ('sendMessage','closeForumTopic','reopenForumTopic') for c in fake.call_args_list)


def test_topic_discovery_scoped_private_metadata_only(monkeypatch):
    from contextlib import asynccontextmanager
    from telethon import types
    from signalflex import onboarding as module
    topic=types.ForumTopic(12,None,types.PeerChannel(1),'Signals',0,123,0,0,0,0,0,0,types.PeerUser(1),types.PeerNotifySettings(),closed=True)
    entity=types.Channel(1,'SignalFlex',types.ChatPhotoEmpty(),None,megagroup=True,forum=True)
    target=SimpleNamespace(id=-1001,entity=entity,is_group=True)
    client=AsyncMock(return_value=SimpleNamespace(topics=[topic],messages=['NEVER EXPOSE MESSAGE BODY']))
    client.get_dialogs=AsyncMock(return_value=[target])
    @asynccontextmanager
    async def account_client(pool,account_id):
        assert account_id==7
        yield client
    monkeypatch.setattr(module,'account_client',account_client)
    monkeypatch.setattr(module,'service',lambda request:SimpleNamespace(pool=None))
    check=AsyncMock();monkeypatch.setattr(module,'require_account',check)
    monkeypatch.setattr(module,'enforce',lambda *args:None)
    request=SimpleNamespace(state=SimpleNamespace(principal={'email':'member@example.test'}))
    result=asyncio.run(module.topics(7,-1001,request))
    assert result==[{'id':12,'title':'Signals','closed':True}]
    check.assert_awaited_once_with(request,7)
    assert client.await_args.args[0].limit==100
    entity.username='public_group'
    with pytest.raises(HTTPException):asyncio.run(module.topics(7,-1001,request))
    check.side_effect=HTTPException(403,'Unassigned account')
    client.reset_mock()
    with pytest.raises(HTTPException):asyncio.run(module.topics(7,-1001,request))
    client.assert_not_awaited()
