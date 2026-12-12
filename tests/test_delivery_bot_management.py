import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import FastAPI,HTTPException
from fastapi.testclient import TestClient
from signalflex import delivery_bot_management as module
from signalflex.auth import owner_authorize


def setup(monkeypatch,role='owner'):
    pool=SimpleNamespace(fetchval=AsyncMock(side_effect=['-22',json.dumps({'bot_id':42,'peer_id':-22}),None]),execute=AsyncMock())
    config={'token':'secret-never-return','id':42,'name':'SignalFlex','username':'SignalFlexTestBot'}
    monkeypatch.setattr(module,'delivery_bot_configuration',AsyncMock(return_value=config))
    monkeypatch.setattr(module,'verified_identity',AsyncMock(return_value=config))
    monkeypatch.setattr(module,'verify_destination',AsyncMock())
    request=SimpleNamespace(state=SimpleNamespace(principal={'role':role,'email':'owner@gmail.com'}),
        app=SimpleNamespace(state=SimpleNamespace(pool=pool,runtime=SimpleNamespace(lifecycle_lock=asyncio.Lock()))))
    return request,pool


def test_member_cannot_manage_delivery_bot(monkeypatch):
    async def run():
        request,_=setup(monkeypatch,'member')
        for fn in (module.status,module.verify,module.send_test):
            with pytest.raises(HTTPException) as exc:await fn(request)
            assert exc.value.status_code==403
        module.delivery_bot_configuration.assert_not_awaited()
    asyncio.run(run())


def test_test_message_uses_only_verified_configured_recipient(monkeypatch):
    request,pool=setup(monkeypatch)
    call=AsyncMock(return_value={'message_id':100,'from':{'id':42,'is_bot':True}})
    monkeypatch.setattr(module,'bot_request',call)
    app=FastAPI();app.include_router(module.router,prefix='/api')
    app.state.pool=pool;app.state.runtime=request.app.state.runtime
    async def owner(req:module.Request):req.state.principal={'role':'owner','email':'owner@gmail.com'}
    app.dependency_overrides[owner_authorize]=owner
    with TestClient(app) as client:
        response=client.post('/api/setup/delivery-bot/test',json={'chat_id':12345,'text':'arbitrary content'})
        assert response.status_code==200,response.text
        assert 'secret-never-return' not in response.text
    assert call.await_args.args[1]=='sendMessage'
    assert call.await_args.args[2]['chat_id']==-22
    assert 'arbitrary content' not in call.await_args.args[2]['text']
    module.verify_destination.assert_awaited_once()


def test_mismatched_destination_binding_prevents_any_test_send(monkeypatch):
    async def run():
        request,pool=setup(monkeypatch)
        pool.fetchval.side_effect=['-22',json.dumps({'bot_id':99,'peer_id':-22}),None]
        call=AsyncMock();monkeypatch.setattr(module,'bot_request',call)
        with pytest.raises(HTTPException) as exc:await module.send_test(request)
        assert exc.value.status_code==409
        call.assert_not_awaited()
    asyncio.run(run())


def test_changed_bot_identity_prevents_profile_mutation(monkeypatch):
    async def run():
        request,_=setup(monkeypatch)
        module.verified_identity.return_value={'id':99,'token':'secret'}
        call=AsyncMock();monkeypatch.setattr(module,'bot_request',call)
        with pytest.raises(HTTPException) as exc:await module.rename(module.Name(name='SignalFlex'),request)
        assert exc.value.status_code==409
        call.assert_not_awaited()
    asyncio.run(run())


def test_status_uses_database_timestamps_without_claiming_live_verification(monkeypatch):
    async def run():
        request,pool=setup(monkeypatch)
        pool.fetchrow=AsyncMock(return_value={'last_successful_delivery':None,'last_successful_edit':None,'last_error':'Bot permission unavailable','last_edit_error':None})
        result=await module.status(request)
        assert result['verified'] is False and result['last_successful_delivery'] is None
        assert result['last_error']=='Bot permission unavailable'
        assert 'token' not in result
        module.verified_identity.assert_not_awaited()
    asyncio.run(run())


def test_routes_reject_anonymous_requests(monkeypatch):
    monkeypatch.setenv('AUTH_MODE','cloudflare')
    app=FastAPI();app.include_router(module.router,prefix='/api')
    with TestClient(app) as client:
        assert client.get('/api/setup/delivery-bot/status').status_code==401
        assert client.post('/api/setup/delivery-bot/test').status_code==401


@pytest.mark.parametrize('action,method,payload',[
    ('name','setMyName',{'name':'SignalFlex'}),
    ('description','setMyDescription',{'description':'Private signal delivery bot'})])
def test_profile_updates_call_bot_api_and_store_only_encrypted_config(monkeypatch,action,method,payload):
    from contextlib import asynccontextmanager
    from cryptography.fernet import Fernet
    from signalflex.secrets import decrypt
    async def run():
        request,pool=setup(monkeypatch)
        monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
        @asynccontextmanager
        async def transaction():yield
        @asynccontextmanager
        async def acquire():yield pool
        pool.acquire=acquire;pool.transaction=transaction
        call=AsyncMock(return_value=True);monkeypatch.setattr(module,'bot_request',call)
        body=module.Name(**payload) if action=='name' else module.Description(**payload)
        function=module.rename if action=='name' else module.description
        result=await function(body,request)
        assert 'token' not in result
        assert call.await_args.args[1:]==(method,payload)
        saved=pool.execute.await_args_list[0].args[1]
        assert 'secret-never-return' not in saved
        assert json.loads(decrypt(saved))['token']=='secret-never-return'
        assert 'audit_events' in pool.execute.await_args_list[1].args[0]
    asyncio.run(run())


def test_topic_test_uses_saved_thread_and_rejects_stale_binding(monkeypatch):
    async def run():
        request,pool=setup(monkeypatch)
        call=AsyncMock(return_value={'message_id':100,'from':{'id':42},'message_thread_id':12})
        monkeypatch.setattr(module,'bot_request',call)
        pool.fetchval.side_effect=['-22',json.dumps({'bot_id':42,'peer_id':-22,'thread_id':12}),'12']
        await module.send_test(request)
        assert call.await_args.args[2]['message_thread_id']==12
        pool.fetchval.side_effect=['-22',json.dumps({'bot_id':42,'peer_id':-22,'thread_id':11}),'12']
        call.reset_mock()
        with pytest.raises(HTTPException):await module.send_test(request)
        call.assert_not_awaited()
    asyncio.run(run())
