"""Destination configuration never sends a signal or changes the sending bot."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from signalflex import routing_api


def request_for(conn, role='owner'):
    @asynccontextmanager
    async def acquire():
        yield conn
    pool=SimpleNamespace(acquire=acquire)
    request=SimpleNamespace(state=SimpleNamespace(principal={'role':role,'email':'owner@example.test'}),
        app=SimpleNamespace(state=SimpleNamespace(pool=pool,runtime=SimpleNamespace(lifecycle_lock=asyncio.Lock()))))
    return request


class Connection:
    def __init__(self):
        self.execute=AsyncMock()
        self.fetchval=AsyncMock(return_value=False)
        self.fetchrow=AsyncMock(return_value=None)
        self.fetch=AsyncMock(return_value=[])
    @asynccontextmanager
    async def transaction(self):
        yield


@pytest.mark.parametrize('field,value', [('peer_id',123),('thread_id',0),('source_ids',[1,1]),('source_ids',[0]),('label','  ')])
def test_invalid_destination_input_is_rejected(field,value):
    values={'account_id':1,'peer_id':-10,'label':'E',field:value}
    with pytest.raises(ValidationError):routing_api.RouteInput(**values)


def test_owner_only_save(monkeypatch):
    async def run():
        conn=Connection()
        request=request_for(conn,'member')
        for call in [routing_api.save(routing_api.RouteInput(account_id=1,peer_id=-10,label='E'),request),
                     routing_api.state(request)]:
            with pytest.raises(HTTPException) as exc:await call
            assert exc.value.status_code==403
        conn.execute.assert_not_awaited()
    asyncio.run(run())


def test_save_requires_telegram_verification_and_preserves_topic_history(monkeypatch):
    async def run():
        conn=Connection();request=request_for(conn)
        body=routing_api.RouteInput(account_id=1,peer_id=-10,label='E',thread_id=2,source_ids=[1],enabled=True)
        verify=AsyncMock(side_effect=HTTPException(422,'Bot cannot send'))
        monkeypatch.setattr(routing_api,'verify_selection',verify)
        with pytest.raises(HTTPException):await routing_api.save(body,request)
        conn.execute.assert_not_awaited()
        verify.side_effect=None;verify.return_value={'id':42}
        conn.fetchrow.return_value={'id':1,'thread_id':3}
        with pytest.raises(HTTPException) as exc:await routing_api.save(body,request)
        assert exc.value.status_code==409 and 'topic' in exc.value.detail
        assert not any('destination_mapping_saved' in str(a) for a in conn.execute.await_args_list)
    asyncio.run(run())


def test_save_drains_only_secondary_and_never_changes_primary_or_bot(monkeypatch):
    async def run():
        conn=Connection();request=request_for(conn)
        body=routing_api.RouteInput(account_id=1,peer_id=-10,label='E',source_ids=[1,2],enabled=True)
        monkeypatch.setattr(routing_api,'verify_selection',AsyncMock(return_value={'id':42}))
        conn.fetchrow.return_value={'id':7,'thread_id':None}
        conn.fetchval.return_value=True
        with pytest.raises(HTTPException) as exc:await routing_api.save(body,request)
        assert exc.value.status_code==409 and 'queue' in exc.value.detail
        assert conn.fetchval.await_args.args[1]==7
        assert not any('INSERT INTO destination_routes' in str(a) for a in conn.fetchrow.await_args_list)
        conn.fetchval.return_value=False
        conn.fetchrow.side_effect=[None,{'id':8,'peer_id':-10,'thread_id':None}]
        result=await routing_api.save(body,request)
        assert result['id']==8
        sql,args=conn.fetchrow.await_args.args[0],conn.fetchrow.await_args.args[1:]
        assert 'INSERT INTO destination_routes' in sql
        assert args==('E',-10,None,True,False,[1,2],42,True,body.account_id)
        assert 'discovery_account_id=EXCLUDED.discovery_account_id' in sql
        assert not any('app_settings' in str(a) or 'ai_jobs' in str(a) for a in conn.execute.await_args_list)
    asyncio.run(run())


@pytest.mark.parametrize('case', ['source_loop','primary','protected'])
def test_secondary_cannot_replace_primary_or_use_protected_ai_sources(case,monkeypatch):
    async def run():
        body=routing_api.RouteInput(account_id=1,peer_id=-10,label='E',source_ids=[1],enabled=True,
                                   all_sources=case=='all_sources')
        async def fetchval(sql,*args):
            if 'telegram_peer_id=' in sql:return case=='source_loop'
            if 'count(*)' in sql:return 1
            if "key='destination'" in sql:return '-10' if case=='primary' else '-99'
            if 'copying_restricted' in sql:return case=='protected'
            raise AssertionError(sql)
        pool=SimpleNamespace(fetchval=fetchval)
        no_telegram=AsyncMock()
        monkeypatch.setattr(routing_api,'verify_destination',no_telegram)
        with pytest.raises(HTTPException):await routing_api.verify_selection(pool,body)
        no_telegram.assert_not_awaited()
    asyncio.run(run())


def test_disable_does_not_verify_telegram_and_refuses_inflight_send(monkeypatch):
    async def run():
        conn=Connection();request=request_for(conn)
        verify=AsyncMock()
        monkeypatch.setattr(routing_api,'verify_selection',verify)
        with pytest.raises(HTTPException) as exc:await routing_api.disable(7,request_for(conn,'member'))
        assert exc.value.status_code==403
        with pytest.raises(HTTPException) as exc:await routing_api.disable(7,request)
        assert exc.value.status_code==404
        conn.fetchrow.return_value={'id':7}
        conn.fetchval.return_value=True
        with pytest.raises(HTTPException) as exc:await routing_api.disable(7,request)
        assert exc.value.status_code==409
        assert not any('UPDATE deliveries' in str(a) for a in conn.execute.await_args_list)
        conn.fetchval.return_value=False
        assert await routing_api.disable(7,request)=={'id':7,'enabled':False}
        verify.assert_not_awaited()
        writes=[a.args for a in conn.execute.await_args_list if a.args[0].startswith('UPDATE')]
        assert any("routing_id=$1 AND status='pending'" in a[0] and a[1]==7 for a in writes)
        assert all('app_settings' not in a[0] and 'ai_jobs' not in a[0] for a in writes)
    asyncio.run(run())


def test_delete_requires_owner_disabled_and_drained_and_keeps_history():
    async def run():
        conn=Connection();request=request_for(conn)
        with pytest.raises(HTTPException) as exc:await routing_api.delete(7,request_for(conn,'member'))
        assert exc.value.status_code==403
        with pytest.raises(HTTPException) as exc:await routing_api.delete(7,request)
        assert exc.value.status_code==404
        conn.fetchrow.return_value={'id':7,'enabled':True,'label':'B'}
        with pytest.raises(HTTPException) as exc:await routing_api.delete(7,request)
        assert exc.value.status_code==409 and 'Disable' in exc.value.detail
        conn.fetchrow.return_value={'id':7,'enabled':False,'label':'B'}
        conn.fetchval.return_value=True
        with pytest.raises(HTTPException) as exc:await routing_api.delete(7,request)
        assert exc.value.status_code==409
        assert not any('DELETE FROM destination_routes' in str(a) for a in conn.execute.await_args_list)
        conn.fetchval.return_value=False
        assert await routing_api.delete(7,request)=={'id':7,'deleted':True}
        sql=[a.args[0] for a in conn.execute.await_args_list]
        assert any('UPDATE deliveries SET routing_id=NULL' in s for s in sql)
        assert any('DELETE FROM destination_routes' in s for s in sql)
        assert not any('DELETE FROM deliveries' in s for s in sql)
    asyncio.run(run())


@pytest.mark.parametrize('options', [{'create_only': True}, {'expected_updated_at': '2025-01-01T00:00:00Z'}])
def test_stale_edit_or_new_group_cannot_overwrite_saved_mapping(monkeypatch, options):
    async def run():
        conn = Connection()
        request = request_for(conn)
        body = routing_api.RouteInput(account_id=1, peer_id=-10, label='Desk', **options)
        monkeypatch.setattr(routing_api, 'verify_selection', AsyncMock(return_value={'id': 42}))
        conn.fetchrow.return_value = {'id': 7, 'thread_id': None, 'updated_at': None}
        with pytest.raises(HTTPException) as exc:
            await routing_api.save(body, request)
        assert exc.value.status_code == 409
        assert conn.fetchrow.await_count == 1
        assert not any('destination_mapping_saved' in str(a) for a in conn.execute.await_args_list)
    asyncio.run(run())
