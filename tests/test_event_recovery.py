import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from telethon import types
from signalflex.collector import Collector
from signalflex.runtime import Runtime


def test_selected_message_events_wake_recovery_without_capturing_album_members():
    async def scenario():
        wake=Mock()
        store=SimpleNamespace(capture=AsyncMock(),capture_album=AsyncMock())
        client=SimpleNamespace(add_event_handler=Mock())
        collector=Collector(client,'a',{-1},store,wake=wake)
        collector.register()
        callback,builder=client.add_event_handler.call_args.args
        assert type(builder).__name__=='NewMessage'
        for mid in (1,2):
            await callback(SimpleNamespace(chat_id=-1,message=SimpleNamespace(peer_id=types.PeerChat(1),id=mid,grouped_id=700)))
        await callback(SimpleNamespace(chat_id=-2,message=SimpleNamespace(peer_id=types.PeerChat(2),id=3)))
        assert wake.call_args_list==[((-1,),),((-1,),)]
        store.capture.assert_not_awaited()
        store.capture_album.assert_not_awaited()
    asyncio.run(scenario())


def test_runtime_registers_events_and_scans_selected_peer_immediately(monkeypatch):
    async def scenario():
        import signalflex.runtime as module
        handler=None
        first_scan=asyncio.Event()
        event_scan=asyncio.Event()
        scanned=[]
        def add_handler(callback,builder):
            nonlocal handler
            handler=callback
        async def recover(self,peer):
            scanned.append(peer)
            if scanned==[-1,-2]:
                first_scan.set()
            if scanned==[-1,-2,-2]:
                event_scan.set()
        client=SimpleNamespace(connect=AsyncMock(),is_user_authorized=AsyncMock(return_value=True),
            get_dialogs=AsyncMock(),add_event_handler=add_handler,disconnect=AsyncMock())
        monkeypatch.setattr(module,'TelegramClient',lambda *a:client)
        monkeypatch.setattr(module,'StringSession',lambda value:value)
        monkeypatch.setattr(module,'decrypt',lambda value:'session')
        monkeypatch.setattr(Collector,'recover',recover)
        monkeypatch.setattr(Collector,'reconcile_edits',AsyncMock())
        # Persistence is exercised separately against PostgreSQL; this fake pool
        # isolates event scheduling and per-source failure/backoff behavior.
        monkeypatch.setattr(module.recovery_history,'begin',AsyncMock(return_value=1))
        monkeypatch.setattr(module.recovery_history,'finish',AsyncMock())
        pool=SimpleNamespace(fetchval=AsyncMock(return_value='encrypted'),execute=AsyncMock())
        runtime=Runtime(pool)
        runtime.expected_accounts = {'a'}
        task=asyncio.create_task(runtime.account('a',1,(-1,-2),123,'hash',-3))
        try:
            async with asyncio.timeout(1):
                await first_scan.wait()
                await runtime.supervisor_wake.wait()
                assert 'a' in runtime.last_scan
                assert runtime.delivery_wake.is_set() and runtime.edit_wake.is_set()
                assert handler is not None
                await handler(SimpleNamespace(chat_id=-2,message=SimpleNamespace(peer_id=types.PeerChat(2),grouped_id=700)))
                await event_scan.wait()
            assert scanned==[-1,-2,-2]
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        client.disconnect.assert_awaited_once()
    asyncio.run(scenario())


def test_failed_peer_does_not_starve_healthy_peer_or_repeat_before_backoff(monkeypatch):
    async def scenario():
        import signalflex.runtime as module
        handler=None
        healthy=asyncio.Event()
        scanned=[]
        class FloodWait(Exception):
            seconds=300
        def register(callback,builder):
            nonlocal handler
            handler=callback
        async def recover(self,peer):
            scanned.append(peer)
            if peer==-1:
                raise FloodWait('secret source title')
            healthy.set()
        client=SimpleNamespace(connect=AsyncMock(),is_user_authorized=AsyncMock(return_value=True),
            get_dialogs=AsyncMock(),add_event_handler=register,disconnect=AsyncMock())
        monkeypatch.setattr(module,'TelegramClient',lambda *a:client)
        monkeypatch.setattr(module,'StringSession',lambda value:value)
        monkeypatch.setattr(module,'decrypt',lambda value:'session')
        monkeypatch.setattr(Collector,'recover',recover)
        monkeypatch.setattr(Collector,'reconcile_edits',AsyncMock())
        # Persistence is exercised separately against PostgreSQL; this fake pool
        # isolates event scheduling and per-source failure/backoff behavior.
        monkeypatch.setattr(module.recovery_history,'begin',AsyncMock(return_value=1))
        monkeypatch.setattr(module.recovery_history,'finish',AsyncMock())
        pool=SimpleNamespace(fetchval=AsyncMock(return_value='encrypted'),execute=AsyncMock())
        runtime=Runtime(pool)
        task=asyncio.create_task(runtime.account('a',1,(-1,-2),123,'hash',-3))
        try:
            async with asyncio.timeout(1):
                await healthy.wait()
                healthy.clear()
                await handler(SimpleNamespace(chat_id=-1,message=SimpleNamespace(peer_id=types.PeerChat(1))))
                await handler(SimpleNamespace(chat_id=-2,message=SimpleNamespace(peer_id=types.PeerChat(2))))
                await healthy.wait()
            assert scanned==[-1,-2,-2]
            assert runtime.scan_state['a'][-1]['phase']=='error'
            assert runtime.scan_state['a'][-2]['phase']=='idle'
            assert runtime.scan_state['a'][-1]['retry_at']-module.time.monotonic()>290
            assert 'secret source title' not in str(pool.execute.await_args_list)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    asyncio.run(scenario())
