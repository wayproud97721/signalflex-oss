import asyncio
from datetime import UTC, datetime
import json
import secrets
from unittest.mock import AsyncMock

import httpx

from signalflex.pilotx_webhook import encode_signal, export_restricted_once, encode_restricted


def test_rule_crosscheck_preserves_exact_prices():
    row = dict(source_id='synthetic', title='Synthetic', message_id='synthetic', revision=1,
               posted_at=datetime.now(UTC), text='BUY GOLD ENTRY 100.25 SL 90.10 TP 120.50',
               media_reference=None)
    payload = json.loads(encode_signal(row, datetime.now(UTC)))
    assert payload['rule_parse'] == dict(symbol='XAUUSD', side='BUY', entry=['100.25'],
                                        sl='90.10', tps=['120.50'])
    assert payload['original_text'] == row['text']


def job():
    return dict(id='synthetic-job', source_id='synthetic', source_label='Synthetic',
                telegram_message_id='synthetic-message', revision=1, posted_at=datetime.now(UTC),
                input_text=None, image_sha256='synthetic-image', wire_message_id='opaque',
                extraction={'symbol': 'GOLD', 'direction': 'BUY', 'entry_price': '100',
                            'stop_loss': '90', 'take_profits': ['120'], 'verified': True})


def test_erased_original_is_not_replaced_by_ai_output_or_claimed_verified():
    row = job()
    row['output_text'] = 'AI generated BUY GOLD ENTRY 100 SL 90 TP 120'
    payload = json.loads(encode_restricted(row, datetime.now(UTC)))
    assert payload['original_text'] == ''
    assert payload['rule_parse'] is None
    assert payload['has_image'] is True
    assert payload['ai_extract']['verified'] is False
    assert payload['message_id'] == 'opaque'


def test_restricted_export_is_disabled_and_respects_restore_pause(monkeypatch):
    conn = AsyncMock()
    monkeypatch.delenv('PILOTX_WEBHOOK_ENABLED', raising=False)
    assert asyncio.run(export_restricted_once(conn, None, '', b'')) == 0
    conn.fetch.assert_not_called()
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn.fetchval.return_value = 'true'
    assert asyncio.run(export_restricted_once(conn, None, 'https://example.invalid',
                                             secrets.token_bytes(32))) == 0
    conn.fetch.assert_not_called()


def test_restricted_export_durable_ack_and_source_freshness_filters(monkeypatch):
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn = AsyncMock()
    conn.fetchval.return_value = 'false'
    conn.fetch.return_value = [job()]
    conn.fetchrow.return_value = {'wire_message_id': 'opaque'}
    seen = []
    def receive(request):
        seen.append(json.loads(request.content))
        return httpx.Response(202, json={'signal_id': 'synthetic'})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
            return await export_restricted_once(conn, client, 'https://example.invalid',
                                                 secrets.token_bytes(32))
    assert asyncio.run(run()) == 1
    assert seen[0]['ai_extract']['verified'] is False
    query = conn.fetch.call_args.args[0]
    assert 'a.started_at' in query and 'authorized_confirmed' in query and 's.ai_analysis' in query
    assert 'pilotx_ai_export_receipts' in conn.execute.call_args.args[0]
