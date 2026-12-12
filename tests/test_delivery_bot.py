import asyncio
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from signalflex import delivery_bot as bot

@pytest.mark.parametrize('member,permissions,allowed',[
 ({'status':'member'},{'can_send_messages':True,'can_send_documents':True,'can_send_photos':True},True),
 ({'status':'member'},{'can_send_messages':True,'can_send_documents':False,'can_send_photos':True},False),
 ({'status':'administrator'},{},True),
 ({'status':'left'},{},False),
 ({'status':'restricted','is_member':False,'can_send_messages':True,'can_send_documents':True,'can_send_photos':True},{},False),
])
def test_delivery_bot_private_group_permissions(monkeypatch,member,permissions,allowed):
    fake=AsyncMock(side_effect=[{'id':42,'is_bot':True},{'id':-1001,'type':'supergroup','permissions':permissions},member])
    monkeypatch.setattr(bot,'bot_request',fake)
    if allowed:
        asyncio.run(bot.verify_destination({'id':42,'token':'secret'},-1001))
    else:
        with pytest.raises(HTTPException):asyncio.run(bot.verify_destination({'id':42,'token':'secret'},-1001))
    assert all(call.args[1] not in ('sendMessage','sendDocument') for call in fake.call_args_list)

def test_delivery_bot_rejects_changed_identity_and_public_destination(monkeypatch):
    for responses in ([{'id':99,'is_bot':True}], [{'id':42,'is_bot':True},{'id':-1001,'type':'supergroup','username':'public'}]):
        monkeypatch.setattr(bot,'bot_request',AsyncMock(side_effect=responses))
        with pytest.raises(HTTPException):asyncio.run(bot.verify_destination({'id':42,'token':'secret'},-1001))
    assert 'token' not in bot.metadata({'id':42,'token':'secret','username':'bot','name':'Bot'})
