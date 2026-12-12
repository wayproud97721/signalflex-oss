import asyncio
import json
import secrets
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from signalflex import pilotx_webhook as exporter


def row(identity='first'):
    return dict(source_id='fixture', title='Fixture', message_id=identity, revision=1,
                posted_at=datetime.now(UTC), text='GOLD BUY NOW\nSL 90\nTP 120', media_reference=None)


@pytest.mark.parametrize(('text','entry'), [
    ('GOLD BUY NOW\nSL 90\nTP 120', []),
    ('GOLD BUY 100\nSL 90\nTP 120', ['100']),
    ('GOLD BUY ENTRY ZONE 100-105\nSL 90\nTP 120', ['100','105']),
])
def test_normalized_entries_preserve_original(text, entry):
    original = row()
    original['text'] = text
    body = json.loads(exporter.encode_signal(original, datetime.now(UTC)))
    assert body['original_text'] == text
    assert body['rule_parse'] == dict(symbol='XAUUSD', side='BUY', entry=entry, sl='90', tps=['120'])


@pytest.mark.parametrize('status', [400, 409, 422])
def test_terminal_row_does_not_block_later_row(monkeypatch, status):
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn = AsyncMock()
    conn.fetch.return_value = [row(), row('second')]
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(status, text='not JSON') if len(requests) == 1 else httpx.Response(202)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            assert await exporter.export_once(conn, client, 'https://example.invalid', secrets.token_bytes(32)) == 1
    asyncio.run(run())
    assert len(requests) == 2
    assert any('alerts' in str(call) and 'failed' in str(call) for call in conn.execute.call_args_list)


@pytest.mark.parametrize('status', [429, 500, 503, None])
def test_transient_failure_records_backoff_and_fresh_signature(monkeypatch, status):
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn = AsyncMock()
    conn.fetch.return_value = [row()]
    requests = []
    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            if status is None:
                raise httpx.ReadTimeout('private provider details')
            return httpx.Response(status)
        return httpx.Response(409, json={'reason': 'duplicate'})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            key = secrets.token_bytes(32)
            assert await exporter.export_once(conn, client, 'https://example.invalid', key) == 0
            assert await exporter.export_once(conn, client, 'https://example.invalid', key) == 1
    asyncio.run(run())
    assert requests[0].headers['X-SF-Nonce'] != requests[1].headers['X-SF-Nonce']
    assert any('retry_after' in str(call) and 'retry' in str(call) for call in conn.execute.call_args_list)
    assert 'retry_after' in conn.fetch.call_args.args[0]


def test_worker_survives_database_error_without_logging_details(monkeypatch, caplog):
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    monkeypatch.setenv('DATABASE_URL', 'fixture')
    monkeypatch.setenv('PILOTX_WEBHOOK_URL', 'https://example.invalid')
    monkeypatch.setenv('PILOTX_WEBHOOK_SECRET', secrets.token_hex(32))
    import asyncpg
    conn = AsyncMock()
    connect = AsyncMock(side_effect=[RuntimeError('private database details'), conn])
    monkeypatch.setattr(asyncpg, 'connect', connect)
    export = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(exporter, 'export_once', export)
    monkeypatch.setattr(exporter.asyncio, 'sleep', AsyncMock())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(exporter.main())
    assert connect.await_count == 2
    assert 'private database details' not in caplog.text

@pytest.mark.parametrize('status', [400, 409, 429, 503])
def test_restricted_rows_share_terminal_and_retry_policy(monkeypatch, status):
    from tests.test_pilotx_enrichment import job
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn = AsyncMock()
    first, second = job(), job()
    second['id'] = 'later-job'
    conn.fetch.return_value = [first, second]
    conn.fetchrow.return_value = {'wire_message_id': 'opaque'}
    seen = []
    def respond(request):
        seen.append(request)
        return httpx.Response(status, text='not JSON') if len(seen) == 1 else httpx.Response(202)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            assert await exporter.export_restricted_once(conn, client, 'https://example.invalid', secrets.token_bytes(32)) == 1
    asyncio.run(run())
    assert len(seen) == 2
    assert 'retry_after' in conn.fetch.call_args.args[0]
    statements = str(conn.execute.call_args_list)
    assert 'pilotx_ai_export_receipts' in statements
    assert ('alerts' if status in (400,409) else "'retry'") in statements

@pytest.mark.parametrize('header', ['XAUUSD BUY 2000-1995', 'BUY GOLD 2000/1995', 'GOLD BUY ZONE 2000 - 1995'])
def test_reverse_written_zone_is_canonical_low_high(header):
    fields=exporter.rule_fields(header+'\nSL 1990\nTP 2010')
    assert fields['entry']==['1995','2000']
