import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from starlette.requests import Request
from signalflex.auth import verify_identity as authorize
from signalflex.collector import Collector
from signalflex.delivery import run_worker, RetryBeforeSend, PermanentFailure
from signalflex.transport import content


@pytest.mark.parametrize('failure,method', [(TimeoutError(), 'uncertain'), (RetryBeforeSend(120), 'retry'), (PermanentFailure('restricted'), 'failed')])
def test_worker_routes_failure_without_blind_resend(failure, method):
    async def scenario():
        store = SimpleNamespace(claim=AsyncMock(side_effect=[{'id': 1}, asyncio.CancelledError()]),
            retry=AsyncMock(), failed=AsyncMock(), uncertain=AsyncMock(), delivered=AsyncMock())
        transport = SimpleNamespace(send=AsyncMock(side_effect=failure))
        with pytest.raises(asyncio.CancelledError):
            await run_worker(store, transport)
        getattr(store, method).assert_awaited_once()
        store.delivered.assert_not_awaited()
        assert transport.send.await_count == 1
    asyncio.run(scenario())


def test_content_preserves_utf16_offsets():
    row = {'text':'ðŸ˜€ bold', 'entities_json':[{'_':'MessageEntityBold','offset':3,'length':4}],
        'title':'Source', 'posted_at':datetime.now(timezone.utc)}
    text, entities = content(row)
    assert text.startswith('ðŸ˜€ bold\n\nFrom Source: Source')
    assert entities[0].offset == 3 and entities[0].length == 4


@pytest.mark.parametrize('committed,expected',[(1,1),(0,0),(None,None)])
def test_capture_failure_stops_ordered_recovery(committed,expected):
    async def scenario():
        from telethon.types import InputPeerChat, PeerChat
        async def history(*args, **kwargs):
            for i in [1,2,3]:
                yield SimpleNamespace(id=i,peer_id=PeerChat(1))
        client = SimpleNamespace(get_input_entity=AsyncMock(return_value=InputPeerChat(1)),
            get_messages=AsyncMock(return_value=[SimpleNamespace(id=3,peer_id=PeerChat(1))]), iter_messages=history)
        store = SimpleNamespace(checkpoint=AsyncMock(return_value=0), capture=AsyncMock(side_effect=[committed, RuntimeError('db down')]))
        collector = Collector(client, 'a', {-1}, store)
        with pytest.raises(RuntimeError):
            await collector.recover(-1)
        assert collector.last_recovered_count == expected
        assert store.capture.await_count == 2
        assert all(c.kwargs['advance'] for c in store.capture.await_args_list)
    asyncio.run(scenario())


def test_auth_fails_closed_and_development_is_explicit(monkeypatch):
    monkeypatch.delenv('AUTH_MODE', raising=False)
    monkeypatch.setenv('DASHBOARD_TOKEN', 'test-only')
    request = Request({'type':'http','headers':[(b'authorization',b'Bearer test-only')]})
    with pytest.raises(HTTPException):
        authorize(request)
    monkeypatch.setenv('AUTH_MODE', 'development')
    assert authorize(request).endswith('@gmail.com')


def test_spoofed_owner_header_rejected(monkeypatch):
    monkeypatch.delenv('AUTH_MODE', raising=False)
    request = Request({'type':'http','headers':[(b'cf-access-authenticated-user-email',b'owner@gmail.com')]})
    with pytest.raises(HTTPException):
        authorize(request)


@pytest.mark.parametrize('body', ['BUY 3500 TP 3510', 'SELL 3500 TP 3490', 'TP HIT'])
def test_delivery_timestamp_follows_source_without_changing_original(body):
    from datetime import timedelta
    text, _ = content({'text': body, 'entities_json': [], 'title': 'Sample source',
                       'posted_at': datetime.now(timezone.utc) - timedelta(minutes=2)})
    assert text.startswith(body + '\n\nFrom Source: Sample source\nPosted ')
