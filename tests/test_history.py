"""History filters describe actual first capture, never today's mappings."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from datetime import datetime, timezone
from fastapi import FastAPI
from fastapi.testclient import TestClient
from signalflex.management import router


def history_client():
    app = FastAPI()
    @app.middleware('http')
    async def test_principal(request,call_next):
        request.state.principal={'id':1,'role':'owner'}
        return await call_next(request)
    app.include_router(router)
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[]), fetchval=AsyncMock(return_value='-999'))
    app.state.pool = pool
    return TestClient(app), pool


def test_history_filters_parse_aware_dates_and_reject_bad_ranges():
    client, pool = history_client()
    assert client.get('/history', params={'account': 12, 'posted_from': '2026-11-24T00:00:00+06:00',
        'posted_before': '2026-11-25T00:00:00+06:00'}).status_code == 200
    args = pool.fetch.call_args.args
    assert args[4] == 12
    assert args[5].astimezone(timezone.utc) == datetime(2026,11,23,18,tzinfo=timezone.utc)
    pool.fetch.reset_mock()
    for params in ({'posted_from':'2026-11-24T00:00:00'},
                   {'posted_from':'2026-11-25T00:00:00Z','posted_before':'2026-11-24T00:00:00Z'},
                   {'account':'not-an-id'}):
        assert client.get('/history',params=params).status_code == 422
    pool.fetch.assert_not_awaited()
