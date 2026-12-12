import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock
import pytest
from telethon import types
from signalflex.collector import Collector,require_group_message
from signalflex.store import PostgresCaptureStore


def test_private_ingestion_rejected_before_any_storage_access():
    async def run():
        pool=SimpleNamespace(acquire=Mock(),execute=AsyncMock())
        store=PostgresCaptureStore(pool,-2)
        private=SimpleNamespace(peer_id=types.PeerUser(7),message='private secret')
        for peer in (7,-1):
            with pytest.raises(ValueError):await store.capture('a',peer,private,advance=True)
            with pytest.raises(ValueError):await store.capture_album('a',peer,[private])
            with pytest.raises(ValueError):await store._capture('a',peer,private)
        with pytest.raises(ValueError):await store.initialize('a',7,1)
        with pytest.raises(ValueError):await store.checkpoint('a',7)
        pool.acquire.assert_not_called();pool.execute.assert_not_awaited()
    asyncio.run(run())


def test_private_and_unselected_events_never_wake_or_capture():
    async def run():
        wake=Mock();store=Mock();client=Mock()
        collector=Collector(client,'a',{7,-1},store,wake)
        for peer,identity in [(7,types.PeerUser(7)),(-1,types.PeerUser(7)),(-2,types.PeerChat(2))]:
            await collector.on_message(SimpleNamespace(chat_id=peer,message=SimpleNamespace(peer_id=identity)))
        wake.assert_not_called();assert not store.mock_calls
        with pytest.raises(ValueError):await collector.recover(7)
        assert not client.mock_calls
        await collector.on_message(SimpleNamespace(chat_id=-1,message=SimpleNamespace(peer_id=types.PeerChat(1))))
        wake.assert_called_once_with(-1)
    asyncio.run(run())


def test_group_channel_identity_allowed_but_cross_peer_rejected():
    require_group_message(-1,SimpleNamespace(peer_id=types.PeerChat(1)))
    require_group_message(-1000000000007,SimpleNamespace(peer_id=types.PeerChannel(7)))
    with pytest.raises(ValueError):require_group_message(-1,SimpleNamespace(peer_id=types.PeerChat(2)))


def test_recovery_private_response_rejected_before_checkpoint_write():
    async def run():
        store=SimpleNamespace(checkpoint=AsyncMock(return_value=None),initialize=AsyncMock())
        client=SimpleNamespace(get_input_entity=AsyncMock(return_value=types.InputPeerChat(1)),get_messages=AsyncMock(return_value=[SimpleNamespace(peer_id=types.PeerUser(7))]))
        with pytest.raises(ValueError):await Collector(client,'a',{-1},store).recover(-1)
        store.initialize.assert_not_awaited()
    asyncio.run(run())
