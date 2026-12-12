import asyncio
from datetime import UTC, datetime
import hashlib
import hmac
import json
import secrets
from unittest.mock import AsyncMock

import httpx

from signalflex.pilotx_webhook import enabled, encode_signal, export_once, signed_headers


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv('PILOTX_WEBHOOK_ENABLED', raising=False)
    assert not enabled()
    conn = AsyncMock()
    assert asyncio.run(export_once(conn, None, '', b'')) == 0
    conn.execute.assert_not_called()


def test_exact_signed_contract():
    now = datetime.now(UTC)
    row = dict(source_id='synthetic', title='Synthetic', message_id='synthetic', revision=2,
               posted_at=now, text='original text', media_reference=None)
    body = encode_signal(row, now)
    key = secrets.token_bytes(32)
    headers = signed_headers(body, key, now)
    expected = hmac.new(key, (headers['X-SF-Timestamp']+'.'+headers['X-SF-Nonce']+'.').encode()
                         +body, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(expected, headers['X-SF-Signature'])
    assert json.loads(body)['original_text'] == row['text']
    assert json.loads(body)['ai_extract'] is None


def test_restored_database_cannot_export(monkeypatch):
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn = AsyncMock()
    conn.fetchval.return_value = 'true'
    assert asyncio.run(export_once(conn, None, 'https://example.invalid/signals',
                                   secrets.token_bytes(32))) == 0
    conn.execute.assert_not_called()


def test_ack_records_receipt_and_no_network(monkeypatch):
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED','true')
    conn = AsyncMock()
    conn.fetch.return_value = [dict(source_id='synthetic', title='Synthetic',
        message_id='synthetic', revision=1, posted_at=datetime.now(UTC),
        text='synthetic', media_reference=None)]
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(202, json={'signal_id':'synthetic'}))) as client:
            assert await export_once(conn, client, 'https://example.invalid/signals',
                                     secrets.token_bytes(32)) == 1
    asyncio.run(run())
    assert conn.execute.call_count == 2
