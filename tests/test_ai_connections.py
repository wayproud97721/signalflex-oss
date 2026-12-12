import asyncio
import json
import os
from types import SimpleNamespace
import asyncpg
import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from signalflex import ai_connections, ai_connections_api as api, ai_engine
from signalflex.ai_provider import (AnthropicCompatibleProvider, KeyRejected, OpenAICompatibleProvider, OutOfCredit,
    ProviderRejected, ProviderUnavailable, QuotaExhausted, provider_for_connection, to_json_schema, validate_base_url, _json_mode_cache)
from signalflex.migrate import migrate

SCHEMA = {'type': 'OBJECT', 'properties': {'ok': {'type': 'BOOLEAN'}, 'symbol': {'type': 'STRING', 'nullable': True}}, 'required': ['ok']}
KEY = 'sk-test-' + 'Z' * 32


@pytest.mark.parametrize('requested', ['openrouter/free', 'example/model:free'])
def test_free_router_resolved_model_has_zero_price_unless_provider_reports_cost(requested):
    row = {'provider': 'openrouter', 'model': requested}
    usage = {'model': 'example/model', 'input_tokens': 10}
    assert ai_connections.cost_of(row, usage) == (0, 'price')
    assert ai_connections.cost_of(row, dict(usage, cost_usd=1)) == (1, 'provider')


def mock(cls, responses, seen, **kwargs):
    def handler(request):
        seen.append((request.url.path, dict(request.headers), json.loads(request.content or b'null')))
        status, body = responses.pop(0)
        if isinstance(body, str):
            return httpx.Response(status, text=body, headers={'content-type': 'text/html'})
        return httpx.Response(status, json=body, headers={'retry-after': '30'} if status == 429 else {})
    return cls(KEY, client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kwargs)


def test_schema_conversion_and_base_url_safety():
    converted = to_json_schema(SCHEMA)
    assert converted['type'] == 'object' and converted['additionalProperties'] is False
    assert converted['properties']['symbol']['type'] == ['string', 'null']
    assert validate_base_url('https://api.example.com/v1/') == 'https://api.example.com/v1'
    for bad in ('http://api.example.com', 'https://localhost:8000', 'https://10.0.0.5/v1', 'https://user:pw@x.com',
            'https://169.254.169.254', 'https://coolify.internal', 'ftp://x.com'):
        with pytest.raises(ValueError):
            validate_base_url(bad)


def test_openai_compatible_falls_back_to_json_object_and_reads_cost():
    _json_mode_cache.clear()
    seen = []
    answer = {'choices': [{'message': {'content': '```json\n{"ok": true, "symbol": "XAUUSD"}\n```'}, 'finish_reason': 'stop'}],
        'usage': {'prompt_tokens': 12, 'completion_tokens': 5, 'cost': 0.00042}, 'model': 'openai/gpt-x'}
    provider = mock(OpenAICompatibleProvider, [(400, {'error': {'message': "Invalid parameter: 'response_format' of type json_schema is not supported"}}),
        (200, answer), (200, answer)], seen, base_url='https://gw.example.com/v1/chat/completions', openrouter=True)
    data, usage = asyncio.run(provider.generate_json('openai/gpt-x', 'read', SCHEMA, b'\x89PNG', 'image/png'))
    assert data == {'ok': True, 'symbol': 'XAUUSD'} and usage == {'input_tokens': 12, 'output_tokens': 5, 'model': 'openai/gpt-x', 'cost_usd': 0.00042}
    assert seen[0][0] == '/v1/chat/completions' and seen[0][2]['response_format']['type'] == 'json_schema'
    assert seen[1][2]['response_format'] == {'type': 'json_object'} and 'JSON Schema' in seen[1][2]['messages'][0]['content'][0]['text']
    assert seen[0][1]['authorization'] == 'Bearer ' + KEY
    asyncio.run(provider.generate_json('openai/gpt-x', 'read', SCHEMA))
    assert seen[2][2]['response_format'] == {'type': 'json_object'}  # the accepted mode is remembered


def test_anthropic_compatible_modes_refusal_and_auth_headers():
    _json_mode_cache.clear()
    seen = []
    tool = {'content': [{'type': 'tool_use', 'name': 'answer', 'input': {'ok': True, 'symbol': None}}], 'stop_reason': 'tool_use',
        'usage': {'input_tokens': 20, 'output_tokens': 7, 'cache_read_input_tokens': 3}, 'model': 'claude-haiku-5-5'}
    provider = mock(AnthropicCompatibleProvider, [(400, {'type': 'error', 'error': {'type': 'invalid_request_error',
        'message': 'output_config: Extra inputs are not permitted'}}), (200, tool)], seen,
        base_url='https://gw.example.com/v1', auth_style='bearer')
    data, usage = asyncio.run(provider.generate_json('claude-haiku-5-5', 'read', SCHEMA, b'\xff\xd8\xff', 'image/jpeg'))
    assert data == {'ok': True, 'symbol': None} and usage['input_tokens'] == 23 and usage['output_tokens'] == 7
    assert seen[0][0] == '/v1/messages' and 'output_config' in seen[0][2] and seen[1][2]['tools'][0]['name'] == 'answer'
    assert seen[1][2]['tool_choice'] == {'type': 'auto'} and seen[1][2]['messages'][0]['content'][0]['type'] == 'image'
    assert seen[0][1]['authorization'] == 'Bearer ' + KEY and 'x-api-key' not in seen[0][1] and seen[0][1]['anthropic-version']
    refusal = {'content': [], 'stop_reason': 'refusal', 'stop_details': {'category': 'cyber', 'explanation': 'Not allowed'}, 'usage': {}}
    with pytest.raises(ProviderRejected) as error:
        asyncio.run(mock(AnthropicCompatibleProvider, [(200, refusal)], []).generate_json('m', 'p', SCHEMA))
    assert 'declined' in str(error.value) and 'cyber' in str(error.value)


def test_errors_are_plain_words_with_the_key_removed():
    cases = [
        (401, {'error': {'message': 'Incorrect API key provided: ' + KEY, 'type': 'invalid_request_error'}}, KeyRejected, 'rejected'),
        (402, {'error': {'message': 'Insufficient credits'}}, OutOfCredit, 'no credit'),
        (400, {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': 'Your credit balance is too low'}}, OutOfCredit, 'no credit'),
        (429, {'error': {'message': 'Rate limit reached', 'code': 'rate_limit_exceeded'}}, QuotaExhausted, 'Rate limit'),
        (404, {'error': {'message': 'The model `gpt-nope` does not exist'}}, ProviderRejected, 'model name or the base URL'),
        (503, {'error': {'message': 'overloaded'}}, ProviderUnavailable, 'busy or down'),
        (200, '<html>Welcome to our reseller</html>', ProviderRejected, 'web page'),
    ]
    for status, body, kind, words in cases:
        with pytest.raises(kind) as error:
            asyncio.run(mock(OpenAICompatibleProvider, [(status, body)], [], base_url='https://gw.example.com/v1').list_models())
        assert words in str(error.value) and KEY not in str(error.value), str(error.value)
        assert error.value.http_status == status or status == 200
    with pytest.raises(QuotaExhausted) as error:
        asyncio.run(mock(OpenAICompatibleProvider, [(429, {'error': {'message': 'slow down'}})], []).list_models())
    assert 25 <= (error.value.resume_at - __import__('datetime').datetime.now(__import__('datetime').timezone.utc)).total_seconds() <= 31


def test_provider_factory_maps_each_connection_type():
    base = {'id': 1, 'api_key': KEY, 'extra_headers': {'X-Team': 'a'}, 'auth_style': None, 'base_url': None}
    assert provider_for_connection({**base, 'provider': 'openai', 'api_format': 'openai'}).base_url == 'https://api.openai.com/v1'
    router = provider_for_connection({**base, 'provider': 'openrouter', 'api_format': 'openai'})
    assert router.openrouter and router.extra_headers['X-Team'] == 'a'
    assert provider_for_connection({**base, 'provider': 'anthropic', 'api_format': 'anthropic'}).base_url == 'https://api.anthropic.com'
    custom = provider_for_connection({**base, 'provider': 'custom', 'api_format': 'anthropic', 'base_url': 'https://gw.example.com/v1'})
    assert isinstance(custom, AnthropicCompatibleProvider) and custom.base_url == 'https://gw.example.com'
    with pytest.raises(ValueError):
        api.ConnectionCreate(provider='custom', name='x', model='m', api_key=KEY)
    with pytest.raises(ValueError):
        api.ConnectionFields(extra_headers={'Authorization': 'Bearer x'})


def test_reasoning_model_allowlist_is_extensible(monkeypatch):
    from signalflex import ai_provider
    monkeypatch.setattr(ai_provider, 'NO_REASONING_MODELS', {'test/fast:free'})
    seen = []
    response = {'choices': [{'message': {'content': '{"ok": true}'}}]}
    provider = mock(OpenAICompatibleProvider, [(200, response)] * 2, seen, openrouter=True)
    for model in ('test/fast:free', 'test/standard:free'):
        asyncio.run(provider.generate_json(model, 'test', SCHEMA))
    assert seen[0][2]['reasoning'] == {'enabled': False}
    assert 'reasoning' not in seen[1][2]


def test_free_vision_fast_mode_only_on_openrouter():
    seen = []
    answer = {'choices': [{'message': {'content': '{"ok":true}'}}]}
    for router in (True, False):
        provider = mock(OpenAICompatibleProvider, [(200, answer)], seen, openrouter=router)
        asyncio.run(provider.generate_json('nvidia/nemotron-3.5-super-vl:free', 'read', SCHEMA, b'image', 'image/png'))
        assert seen[-1][2].get('reasoning') == ({'enabled': False} if router else None)


@pytest.mark.parametrize('slow', [True, False])
def test_free_first_then_claude_only_on_timeout(monkeypatch, slow):
    from unittest.mock import AsyncMock
    rows = [{'id': i, 'name': name, 'model': name, 'paused_until': None}
            for i, name in enumerate(('OpenRouter Free', 'Claude'), 1)]
    pool = SimpleNamespace(fetch=AsyncMock(return_value=rows))
    monkeypatch.setattr(ai_connections, 'with_secret', lambda r: r)
    monkeypatch.setattr(ai_connections, 'record_success', AsyncMock(return_value={}))
    monkeypatch.setattr(ai_connections, 'record_failure', AsyncMock())
    monkeypatch.setattr(ai_connections, 'event', AsyncMock())
    calls = []

    async def generate(model, prompt, schema, image, mime):
        assert image == b'image' and mime == 'image/png'
        calls.append(model)
        if slow and model == 'OpenRouter Free':
            try:
                await asyncio.Event().wait()
            finally:
                calls.append('cancelled')
        return {'ok': True}, {}

    async def run():
        provider = SimpleNamespace(generate_json=generate)
        async with asyncio.timeout(8):
            result, _ = await ai_connections.generate_json(pool, 'read', SCHEMA, b'image', 'image/png',
                provider_factory=lambda row: provider)
        assert result == {'ok': True}
        assert calls == (['OpenRouter Free', 'cancelled', 'Claude'] if slow else ['OpenRouter Free'])
        if slow:
            assert 4900 <= ai_connections.record_failure.await_args.args[3] < 7000

    asyncio.run(run())


class Scripted:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    async def generate_json(self, model, prompt, schema, image=None, mime=None):
        self.calls.append(model)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def list_models(self):
        return [{'id': 'model-a', 'price_input_per_mtok': 1.0, 'price_output_per_mtok': 2.0}]


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_connections_persist_fallback_recover_and_track_cost(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY', Fernet.generate_key().decode())

    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=3)
        saved = {r['key']: r['value'] for r in await pool.fetch("SELECT key,value FROM app_settings WHERE key IN ('ai_config','ai_runtime')")}
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool, ai_wake=asyncio.Event())),
            state=SimpleNamespace(principal={'id': None, 'role': 'owner'}))
        try:
            await pool.execute("DELETE FROM app_settings WHERE key IN ('ai_config','ai_runtime')")
            await pool.execute('DELETE FROM ai_connections; DELETE FROM ai_calls; DELETE FROM ai_connection_events')
            # Old single-key settings move into a connection once, and the old key is removed from settings.
            await ai_engine.save_ai_settings(pool, {'enabled': True, 'api_key': 'AQ.' + 'q' * 40, 'model': 'gemini-3.5-flash-lite'})
            listing = await api.list_connections(request)
            assert [c['name'] for c in listing['connections']] == ['Google Gemini'] and listing['connections'][0]['role'] == 'primary'
            assert 'api_key' not in await ai_engine.ai_settings(pool) or not (await ai_engine.ai_settings(pool)).get('api_key')
            assert 'q' * 40 not in json.dumps(listing)
            gemini_id = listing['connections'][0]['id']

            # Add a custom gateway as primary: the Gemini one becomes a fallback.
            custom = await api.create_connection(api.ConnectionCreate(provider='custom', name='Reseller', model='model-a', api_key=KEY,
                base_url='https://gw.example.com/v1', api_format='openai', extra_headers={'X-Org': 'secret-org'}, role='primary',
                price_input_per_mtok=1.5, price_output_per_mtok=6), request)
            assert custom['role'] == 'primary' and custom['header_names'] == ['X-Org'] and KEY not in json.dumps(custom)
            stored = await pool.fetchval('SELECT secret FROM ai_connections WHERE id=$1', custom['id'])
            assert KEY not in stored and 'secret-org' not in stored
            assert await pool.fetchval('SELECT role FROM ai_connections WHERE id=$1', gemini_id) == 'fallback'
            with pytest.raises(HTTPException) as duplicate:
                await api.create_connection(api.ConnectionCreate(provider='openai', name='reseller', model='m', api_key=KEY), request)
            assert duplicate.value.status_code == 409

            # Primary stays busy through its retries -> fallback answers. Every attempt is logged.
            busy = ProviderUnavailable('The service is busy (HTTP 503)')
            providers = {custom['id']: Scripted([busy,
                ({'ok': True}, {'input_tokens': 1000, 'output_tokens': 500})]),
                gemini_id: Scripted([({'ok': True}, {'input_tokens': 10, 'output_tokens': 4, 'model': 'gemini-3.5-flash-lite'})])}
            factory = lambda conn: providers[conn['id']]
            data, info = await ai_connections.generate_json(pool, 'p', SCHEMA, provider_factory=factory)
            assert data == {'ok': True} and info['connection_name'] == 'Google Gemini' and info['fallback'] and info['cost_source'] == 'unknown'
            calls = await pool.fetch('SELECT * FROM ai_calls ORDER BY id')
            assert [(c['connection_name'], c['ok'], c['fallback']) for c in calls] == [('Reseller', False, False), ('Google Gemini', True, True)]  # no retry: straight to the fallback
            assert 'busy' in calls[0]['error_message'] and calls[0]['error_kind'] == 'unavailable'
            row = await pool.fetchrow('SELECT * FROM ai_connections WHERE id=$1', custom['id'])
            assert row['status'] == 'unavailable' and row['consecutive_failures'] == 1
            kinds = [e['kind'] for e in await ai_connections.recent_events(pool)]
            assert 'error' in kinds and 'fallback_used' in kinds

            # With a fallback waiting, the earlier connection gets no retry and a short time limit.
            assert ai_connections.FAST_FALLBACK_SECONDS == 5
            providers[custom['id']].answers = [({'ok': True}, {'input_tokens': 1000, 'output_tokens': 500})]
            await pool.execute("UPDATE ai_connections SET status='unavailable',consecutive_failures=1 WHERE id=$1", custom['id'])

            # The primary works again: a "recovered" event, and the cost uses the owner's price.
            data, info = await ai_connections.generate_json(pool, 'p', SCHEMA, provider_factory=factory)
            assert info['connection_name'] == 'Reseller' and info['cost_usd'] == pytest.approx(0.0045) and info['cost_source'] == 'price'
            assert (await ai_connections.recent_events(pool, 1))[0]['kind'] == 'recovered'
            assert (await pool.fetchrow('SELECT status, consecutive_failures FROM ai_connections WHERE id=$1', custom['id']))['status'] == 'ok'

            # Engine path: GatewayProvider records which connection answered on the job.
            gateway = ai_connections.GatewayProvider(pool, provider_factory=lambda conn: Scripted([({'ok': True}, {'input_tokens': 1, 'output_tokens': 1, 'cost_usd': 0.25})]))
            _, usage = await gateway.generate_json('ignored', 'p', SCHEMA)
            assert usage['connection'] == 'Reseller' and gateway.last_info['cost_source'] == 'provider'

            # All connections fail with a bad key: one combined error naming each connection.
            bad = lambda conn: Scripted([KeyRejected('The API key was rejected (HTTP 401)')])
            with pytest.raises(KeyRejected) as error:
                await ai_connections.generate_json(pool, 'p', SCHEMA, provider_factory=bad)
            assert 'Reseller:' in str(error.value) and 'Google Gemini:' in str(error.value)

            # Quota on the primary pauses only that connection until its reset.
            quota = QuotaExhausted(ai_connections.now() + __import__('datetime').timedelta(minutes=5), 'rate limit')
            providers[custom['id']].answers = [quota]
            providers[gemini_id].answers = [({'ok': True}, {'input_tokens': 1, 'output_tokens': 1})]
            await ai_connections.generate_json(pool, 'p', SCHEMA, provider_factory=factory)
            usable, _ = await ai_connections.chain(pool)
            assert [r['name'] for r in usable] == ['Google Gemini']

            # Test connection: lists models (with price list) and makes a tiny call, logged as a test.
            result = await ai_connections.test(pool, custom['id'], provider_factory=lambda conn: Scripted([({'ok': True}, {'input_tokens': 5, 'output_tokens': 2})]))
            assert result['ok'] and result['models_count'] == 1 and result['model_listed'] and result['latency_ms'] is not None
            assert await pool.fetchval('SELECT is_test FROM ai_calls ORDER BY id DESC LIMIT 1')
            failed = await ai_connections.test(pool, custom['id'], provider_factory=lambda conn: Scripted([OutOfCredit('The account has no credit (HTTP 402)')]))
            assert not failed['ok'] and failed['error_kind'] == 'credit' and 'no credit' in failed['error']
            # The real endpoint returns the result plus the stored, key-free connection.
            monkeypatch.setattr(ai_connections, 'provider_for_connection', lambda conn: Scripted([({'ok': True}, {'input_tokens': 1, 'output_tokens': 1})]))
            response = await api.test_connection(custom['id'], request)
            assert response['result']['ok'] and response['connection']['status'] == 'ok' and KEY not in json.dumps(response)

            # Edit: a new model resets status to untested; a new key is re-encrypted; blank fields keep values.
            edited = await api.update_connection(custom['id'], api.ConnectionFields(model='model-b', api_key='sk-new-' + 'Y' * 30), request)
            assert edited['model'] == 'model-b' and edited['status'] == 'untested' and edited['key_masked'].endswith('YYYY')
            conn = ai_connections.with_secret(await pool.fetchrow('SELECT * FROM ai_connections WHERE id=$1', custom['id']))
            assert conn['api_key'] == 'sk-new-' + 'Y' * 30 and conn['extra_headers'] == {'X-Org': 'secret-org'}
            cleared = await api.update_connection(custom['id'], api.ConnectionFields(clear_prices=True), request)
            assert cleared['price_input_per_mtok'] is None

            # Roles: making Gemini primary demotes the reseller to fallback; "off" connections are never called.
            overview = await api.set_role(gemini_id, api.RoleInput(role='primary'), request)
            assert [(c['name'], c['role']) for c in overview['connections']] == [('Google Gemini', 'primary'), ('Reseller', 'fallback')]
            await api.set_role(custom['id'], api.RoleInput(role='off'), request)
            _, configured = await ai_connections.chain(pool)
            assert [r['name'] for r in configured] == ['Google Gemini']

            # Totals: tokens and cost by period and by connection; no spending limit.
            summary = await ai_connections.usage_summary(pool)
            assert summary['spending_limit'] is None and summary['totals']['today']['calls'] >= 5
            assert summary['totals']['today']['cost_usd'] == pytest.approx(0.2545 + 0.0000195 + 0.0000075)  # gateway calls plus two priced test calls
            assert summary['totals']['today']['tests'] >= 3
            today = summary['today_by_connection']
            assert len({r['connection_id'] for r in today}) == len(today)
            assert sum(r['cost_usd'] for r in today) == pytest.approx(summary['totals']['today']['cost_usd'])
            assert sum(r['unpriced'] for r in today) == summary['totals']['today']['unpriced']

            # Delete keeps the call history and records an event.
            await api.delete_connection(custom['id'], request)
            assert await pool.fetchval("SELECT count(*) FROM ai_calls WHERE connection_name='Reseller'") >= 3
            assert (await ai_connections.recent_events(pool, 1))[0]['kind'] == 'deleted'
        finally:
            await pool.execute('DELETE FROM ai_connections; DELETE FROM ai_calls; DELETE FROM ai_connection_events')
            await pool.execute("DELETE FROM app_settings WHERE key IN ('ai_config','ai_runtime')")
            for key, value in saved.items():
                await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2)', key, value)
            await pool.close()
    asyncio.run(scenario())
