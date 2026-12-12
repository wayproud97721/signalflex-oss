import asyncio
import json
import os
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
import asyncpg
import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from signalflex import ai_api, ai_engine
from signalflex.ai_extract import rule_parse, verify, clean, number, summary
from signalflex.ai_provider import GeminiProvider, QuotaExhausted, KeyRejected, parse_quota, next_pacific_midnight
from signalflex.ai_render import render_levels_chart
from signalflex.migrate import migrate


def test_rule_parser_reads_common_signal_formats_exactly():
    signal, complete = rule_parse('XAUUSD BUY NOW 2350.50\nSL 2340\nTP1 2360\nTP2: 2370')
    assert complete and signal['symbol'] == 'XAUUSD' and signal['direction'] == 'BUY'
    assert signal['entry_price'] == '2350.50' and signal['stop_loss'] == '2340' and signal['take_profits'] == ['2360', '2370']
    signal, complete = rule_parse('Sell gold @ 2,355 - 2,358\nStop loss: 2365\nTP 2340\nTP 2330')
    assert complete and (signal['entry_zone_low'], signal['entry_zone_high']) == ('2,355', '2,358')
    signal, complete = rule_parse('EUR/USD sell limit 1.0850 sl 1.0880 tp 1.0800')
    assert complete and signal['symbol'] == 'EURUSD' and signal['order_type'] == 'limit'
    assert not rule_parse('Good morning traders')[1]
    # Conflicting directions are never guessed.
    signal, complete = rule_parse('XAUUSD BUY 2350 or SELL 2360 SL 2340 TP 2370')
    assert not complete and 'direction' in signal['uncertain_fields']


def test_verification_never_trusts_a_price_missing_from_the_input():
    text = 'XAUUSD BUY 2350 SL 2340 TP 2360'
    ai = clean({'is_trading_signal': True, 'symbol': 'XAUUSD', 'direction': 'BUY', 'entry_price': '2350',
        'stop_loss': '2340', 'take_profits': ['2360', '2380'], 'visible_text': text})
    issues = verify(ai, source_text=text)
    assert any('2380 was not found' in i for i in issues)
    ai['take_profits'] = ['2360']
    assert verify(ai, source_text=text) == []
    # A second independent reading that differs holds the job for review.
    other = dict(ai, stop_loss='2345')
    assert any('disagree' in i for i in verify(ai, source_text=text, check=other))
    # Levels that contradict the direction are flagged, never "fixed".
    wrong = dict(ai, stop_loss='2360', take_profits=['2340'])
    issues = verify(wrong, source_text=text)
    assert any('not below the entry' in i for i in issues) and wrong['stop_loss'] == '2360'


def test_number_normalisation_is_exact():
    assert number('2,350.50') == number('2350.5')
    assert number('1,0850') == number('1.0850')
    assert number('abc') is None


def test_quota_errors_pause_until_reset_and_never_fall_back():
    now = datetime(2026, 11, 25, 19, 0, tzinfo=timezone.utc)
    daily = parse_quota({'error': {'details': [{'@type': 'type.googleapis.com/google.rpc.QuotaFailure',
        'violations': [{'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier'}]}]}}, now)
    assert daily.scope == 'daily' and daily.tier == 'free' and daily.resume_at == next_pacific_midnight(now)
    minute = parse_quota({'error': {'details': [{'@type': 'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '23s'}]}}, now)
    assert minute.scope == 'per-minute' and (minute.resume_at - now).total_seconds() == 23


def gemini(responses):
    def handler(request):
        assert request.headers['x-goog-api-key'] == 'k' * 39
        assert 'key=' not in str(request.url)
        status, body = responses.pop(0)
        return httpx.Response(status, json=body)
    return GeminiProvider('k' * 39, client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_gemini_provider_reads_json_usage_and_errors():
    answer = {'candidates': [{'content': {'parts': [{'text': '{"is_trading_signal": true}'}]}}],
        'usageMetadata': {'promptTokenCount': 10, 'candidatesTokenCount': 5}}
    data, usage = asyncio.run(gemini([(200, answer)]).generate_json('gemini-2.5-flash', 'p', {}))
    assert data == {'is_trading_signal': True} and usage == {'input_tokens': 10, 'output_tokens': 5}
    with pytest.raises(QuotaExhausted):
        asyncio.run(gemini([(429, {'error': {'status': 'RESOURCE_EXHAUSTED'}})]).generate_json('gemini-2.5-flash', 'p', {}))
    with pytest.raises(KeyRejected):
        asyncio.run(gemini([(400, {'error': {'message': 'API key not valid. Please pass a valid API key.'}})]).list_models())
    models = asyncio.run(gemini([(200, {'models': [
        {'name': 'models/gemini-2.5-flash', 'supportedGenerationMethods': ['generateContent']},
        {'name': 'models/text-embedding-004', 'supportedGenerationMethods': ['embedContent']}]})]).list_models())
    assert [m['id'] for m in models] == ['gemini-2.5-flash']


def test_reconstructed_chart_is_a_labelled_png_from_verified_levels_only():
    signal, _ = rule_parse('XAUUSD SELL 2355 SL 2365 TP 2340')
    png = render_levels_chart(signal)
    assert png.startswith(b'\x89PNG')
    with pytest.raises(ValueError):
        render_levels_chart(rule_parse('hello')[0])
    assert 'SL: 2365' in summary(signal)


def test_ai_engine_has_no_path_from_collected_messages():
    """AI reads only ai_jobs, which only the owner upload endpoint writes."""
    import inspect
    from signalflex import collector, store, outbox, runtime, delivery
    for module in (collector, store, outbox, delivery):
        assert 'ai_' not in inspect.getsource(module).replace('wait_', '').replace('mail_', '')
    # The runtime only hosts the restricted-source watcher, which reads opted-in restricted sources.
    runtime_source = inspect.getsource(runtime)
    assert 'ai_engine' not in runtime_source and 'from signalflex.ai_analysis import run_source_watcher' in runtime_source
    source = inspect.getsource(ai_engine)
    assert 'FROM messages' not in source and 'deliveries' not in source


async def add_connection(request, key='AQ.' + 'x' * 40):
    from signalflex import ai_connections_api
    return await ai_connections_api.create_connection(ai_connections_api.ConnectionCreate(provider='openrouter', name='OpenRouter test',
        model='openrouter/free', api_key=key), request)


class FakeProvider:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    async def generate_json(self, model, prompt, schema, image=None, mime=None):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer, {'input_tokens': 3, 'output_tokens': 2}


class FakeSender:
    def __init__(self, fail=None):
        self.sent, self.fail = [], fail

    async def verify(self):
        return self

    async def send_message(self, peer, text, **kwargs):
        if self.fail:
            raise self.fail
        self.sent.append(('text', peer, text, kwargs.get('message_thread_id')))
        return SimpleNamespace(id=100 + len(self.sent))

    async def send_file(self, peer, path, caption, **kwargs):
        self.sent.append(('photo', peer, caption, open(path, 'rb').read()[:4]))
        return SimpleNamespace(id=100 + len(self.sent))


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_ai_jobs_end_to_end_with_review_quota_pause_and_single_delivery(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY', Fernet.generate_key().decode())

    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=3)
        saved = {r['key']: r['value'] for r in await pool.fetch('SELECT key,value FROM app_settings')}
        tag = uuid.uuid4().hex[:8]
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool, ai_wake=asyncio.Event())),
            state=SimpleNamespace(principal={'id': None, 'role': 'owner'}))
        try:
            await pool.execute('''DELETE FROM app_settings WHERE key IN ('ai_config','ai_runtime','external_effects_suspended',
                'delivery_bot','destination','destination_thread_id','delivery_bot_destination_verified')''')
            # Settings: key is stored encrypted and only shown masked.
            await pool.execute('DELETE FROM ai_connections')
            with pytest.raises(HTTPException):  # AI cannot be enabled without a primary connection
                await ai_api.put_settings(ai_api.AISettingsInput(enabled=True), request)
            connection = await add_connection(request, 'AIza' + 'x' * 35)
            assert connection['role'] == 'primary' and connection['key_masked'].endswith('xxxx') and 'AIza' not in json.dumps(connection)
            assert 'AIza' not in await pool.fetchval('SELECT secret FROM ai_connections WHERE id=$1', connection['id'])
            status = await ai_api.put_settings(ai_api.AISettingsInput(enabled=True), request)
            assert status['enabled'] and status['connection_ready'] and status['connection']['name'] == 'OpenRouter test'
            assert status['free_connection_ready'] and status['available_connections'][0]['model'] == 'openrouter/free'
            with pytest.raises(HTTPException):
                await ai_api.create_job(ai_api.JobInput(source_label='x', text='t', authorized=False), request)

            # 1) Complete text signal: rule parser, no AI call, verified, held for approval by default.
            text = f'XAUUSD BUY 2350 SL 2340 TP 2360 #{tag}'
            first = (await ai_api.create_job(ai_api.JobInput(source_label='Provider email', text=text, authorized=True), request))['id']
            with pytest.raises(HTTPException) as duplicate:
                await ai_api.create_job(ai_api.JobInput(source_label='Provider email', text=text, authorized=True), request)
            assert duplicate.value.status_code == 409
            provider = FakeProvider([])
            assert await ai_engine.step(pool, provider_factory=lambda c: provider)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', first)
            assert job['status'] == 'needs_review' and job['method'] == 'rule_parser' and provider.calls == 0
            assert json.loads(job['issues']) == [] and job['output_kind'] == 'text'
            draft = job['output_text']
            assert 'XAUUSD | BUY SIGNAL' in draft and draft.endswith(text)

            # 2) Image: the AI invents a take profit that is not visible -> held with an issue + alert.
            image = b'\x89PNG\r\n\x1a\n' + tag.encode()
            reading = {'is_trading_signal': True, 'symbol': 'EURUSD', 'direction': 'SELL', 'entry_price': '1.0850',
                'stop_loss': '1.0880', 'take_profits': ['1.0800', '1.0750'], 'visible_text': 'EURUSD SELL 1.0850 SL 1.0880 TP 1.0800',
                'chart_present': True, 'uncertain_fields': []}
            second = (await ai_api.create_job(ai_api.JobInput(source_label='My upload', authorized=True,
                image_base64=__import__('base64').b64encode(image).decode()), request))['id']
            provider = FakeProvider([reading, reading])
            assert await ai_engine.step(pool, provider_factory=lambda c: provider)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', second)
            assert job['status'] == 'needs_review' and job['method'] == 'ai_double_check' and provider.calls == 2
            assert any('1.0750' in i for i in json.loads(job['issues']))
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='ai_review_needed' AND resolved_at IS NULL") == 1
            usage = await pool.fetchrow('SELECT sum(requests) r, sum(succeeded) s FROM ai_usage')
            assert usage['r'] >= 2 and usage['s'] >= 2

            # 3) Quota exhausted: job stays queued, engine pauses and alerts, no model fallback.
            third = (await ai_api.create_job(ai_api.JobInput(source_label='x', text=f'gold chart notes {tag}', authorized=True), request))['id']
            reset = datetime(2099, 1, 1, tzinfo=timezone.utc)
            provider = FakeProvider([QuotaExhausted(reset, 'daily', 'free')])
            assert await ai_engine.step(pool, provider_factory=lambda c: provider)
            assert await pool.fetchval('SELECT status FROM ai_jobs WHERE id=$1', third) == 'queued'
            assert (await ai_engine.runtime_state(pool))['pause_reason'] == 'quota'
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='ai_quota_exhausted' AND resolved_at IS NULL") == 1
            assert not await ai_engine.step(pool, provider_factory=lambda c: FakeProvider([]))  # paused: nothing runs
            await ai_engine.update_state(pool, paused_until=None)
            provider = FakeProvider([clean({'is_trading_signal': False, 'visible_text': 'gold chart notes'})])
            assert await ai_engine.step(pool, provider_factory=lambda c: provider)
            assert await pool.fetchval('SELECT status FROM ai_jobs WHERE id=$1', third) == 'needs_review'
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='ai_quota_exhausted' AND resolved_at IS NULL") == 0

            # 4) Approve: without a verified destination nothing is sent.
            await ai_api.approve(first, ai_api.Approval(), request)
            sender = FakeSender()
            assert not await ai_engine.deliver_next(pool, lambda b: sender)
            assert sender.sent == []
            # With a verified destination it is sent exactly once, to the right topic.
            from signalflex.secrets import encrypt
            await pool.execute("""INSERT INTO app_settings(key,value) VALUES('delivery_bot',$1),('destination','-1005550'),
                ('destination_thread_id','7'),('delivery_bot_destination_verified',$2)
                ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value""",
                encrypt(json.dumps({'token': '1:x', 'id': 42})), json.dumps({'bot_id': 42, 'peer_id': -1005550, 'thread_id': 7}))
            await pool.execute("UPDATE ai_jobs SET next_attempt_at=now() WHERE id=$1", first)
            assert await ai_engine.deliver_next(pool, lambda b: sender)
            assert sender.sent == [('text', -1005550, draft, 7)]
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', first)
            assert job['status'] == 'delivered' and list(job['destination_message_ids']) == [101]
            assert not await ai_engine.deliver_next(pool, lambda b: sender)

            # 5) An unconfirmed send becomes uncertain and is never retried automatically.
            await ai_api.approve(second, ai_api.Approval(output_text='EURUSD SELL 1.0850 SL 1.0880 TP 1.0800'), request)
            failing = FakeSender()
            async def boom(*a, **k):
                raise RuntimeError('network')
            failing.send_file = boom
            assert await ai_engine.deliver_next(pool, lambda b: failing)
            assert await pool.fetchval('SELECT status FROM ai_jobs WHERE id=$1', second) == 'uncertain'
            assert not await ai_engine.deliver_next(pool, lambda b: sender)
            await ai_api.mark_delivered(second, request)

            # 6) Restart recovery: processing is redone, sending becomes uncertain.
            await pool.execute("UPDATE ai_jobs SET status='processing' WHERE id=$1", third)
            await ai_engine.recover(pool)
            assert await pool.fetchval('SELECT status FROM ai_jobs WHERE id=$1', third) == 'queued'

            # 7) Restore isolation: suspended external effects stop all AI and Telegram calls.
            await pool.execute("INSERT INTO app_settings(key,value) VALUES('external_effects_suspended','true')")
            assert not await ai_engine.step(pool, provider_factory=lambda c: FakeProvider([]))

            # Terminal inputs are deletable, but an active descendant blocks the entire operation.
            await pool.execute('UPDATE ai_jobs SET parent_job_id=$1 WHERE id=$2', first, second)
            await pool.execute('UPDATE ai_jobs SET parent_job_id=$1 WHERE id=$2', second, third)
            for state in ('processing', 'sending', 'approved', 'needs_review', 'uncertain', 'queued'):
                await pool.execute('UPDATE ai_jobs SET status=$1 WHERE id=$2', state, third)
                with pytest.raises(HTTPException) as blocked:
                    await ai_api.delete_job(first, request)
                assert blocked.value.status_code == 409
            await pool.execute("UPDATE ai_jobs SET status='failed' WHERE id=$1", second)
            await pool.execute("UPDATE ai_jobs SET status='rejected' WHERE id=$1", third)
            usage = await pool.fetch('SELECT * FROM ai_usage ORDER BY day,model')
            examples = await pool.fetch('SELECT id FROM ai_examples ORDER BY id')
            assert (await ai_api.get_job(first, request))['can_delete']
            assert await ai_api.delete_job(first, request) == {'deleted': 3}
            assert not await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE id=ANY($1)', [first, second, third])
            assert await pool.fetchval('SELECT count(*) FROM audit_events WHERE action=$1', f'ai_job_deleted:{first}:3')
            assert usage == await pool.fetch('SELECT * FROM ai_usage ORDER BY day,model')
            assert examples == await pool.fetch('SELECT id FROM ai_examples ORDER BY id')
        finally:
            await pool.execute("DELETE FROM alerts WHERE kind LIKE 'ai\\_%'")
            await pool.execute('DELETE FROM ai_jobs')
            await pool.execute('DELETE FROM app_settings')
            for key, value in saved.items():
                await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2)', key, value)
            await pool.close()
    asyncio.run(scenario())


def test_suggested_model_is_newest_stable_flash_and_errors_explain_cause():
    from signalflex.ai_provider import suggest_model, ProviderRejected
    models = [{'id': i} for i in ('gemini-2.5-flash', 'gemini-3.5-flash', 'gemini-3.5-flash-lite', 'gemini-3.5-pro',
        'gemini-4-flash-preview', 'gemini-flash-latest')]
    assert suggest_model(models) == 'gemini-3.5-flash'
    assert suggest_model([{'id': 'gemini-4-flash-preview'}]) == 'gemini-4-flash-preview'
    assert suggest_model([{'id': 'gemini-3.5-pro'}]) is None
    body = {'error': {'code': 404, 'status': 'NOT_FOUND', 'message': 'models/gemini-2.5-flash is no longer available to new users.'}}
    with pytest.raises(ProviderRejected) as error:
        asyncio.run(gemini([(404, body)]).generate_json('gemini-2.5-flash', 'p', {}))
    assert 'NOT_FOUND' in str(error.value) and 'no longer available' in str(error.value)
    leak = {'error': {'status': 'UNAUTHENTICATED', 'message': 'bad ' + 'k' * 39,
        'details': [{'reason': 'ACCESS_TOKEN_TYPE_UNSUPPORTED'}]}}
    with pytest.raises(KeyRejected) as error:
        asyncio.run(gemini([(401, leak)]).list_models())
    assert 'k' * 39 not in str(error.value) and 'ACCESS_TOKEN_TYPE_UNSUPPORTED' in str(error.value)


@pytest.mark.parametrize('alias,symbol', [('Gold','XAUUSD'), ('SILVER','XAGUSD')])
def test_update_and_signal_use_the_same_symbol_and_only_explicit_results(alias, symbol):
    from signalflex import ai_analysis, signal_format
    text = alias + ' TP1 hit, +120 pips. Move your SL to entry now and let the rest run.'
    item = ai_analysis.clean({'symbol': alias, 'kind': 'update'}, source_text=text)
    output = signal_format.render(item, [], None, None, delivery=True, source_text=text)
    assert symbol + ' | TAKE PROFIT UPDATE' in output
    assert 'TP1 hit\n+120 pips\nMove SL to entry' in output
    assert 'Entry:' not in output and 'TP1:' not in output
    assert not signal_format.update_facts("If TP2 hit, +20 pips. Don't move SL to entry. TP1 hit?")
    signal, complete = rule_parse(alias + ' BUY 25 SL 24 TP 26')
    assert complete and signal['symbol'] == symbol
    assert not verify(clean(dict(signal, symbol=alias)), source_text=signal['visible_text'], rule=signal)


@pytest.mark.parametrize('field,value', [('direction','SELL'), ('entry_price','27'), ('stop_loss','23'),
    ('symbol','EURUSD'), ('take_profits',['26','28']), ('entry_zone_low','24'), ('entry_zone_high','26')])
def test_optional_chart_disputes_do_not_weaken_core_checks(field, value):
    item, _ = rule_parse('Gold BUY 25 SL 24 TP 26 TP2 27')
    item.update(resistance_levels=['26','28'], support_levels=['22'])
    other = dict(item, resistance_levels=['26.0','30'], support_levels=[])
    assert not verify(item, check=other, image=True)
    assert item['resistance_levels'] == ['26'] and not item['support_levels']
    assert any('disagree' in issue for issue in verify(item, check=dict(other, **{field:value}), image=True))


def test_chart_header_and_explicit_timeframes():
    assert rule_parse('EURUSD SELL 1.1050 SL 1.1080 TP1 1.1020 TP2 1.0990 H1')[0]['timeframe'] == 'H1'
    assert rule_parse('15 min chart')[0]['timeframe'] == 'M15'
    chart = dict(chart_present=True, symbol='Gold', timeframe=None)
    assert clean(dict(chart, visible_text='XAUUSD, 15\n2500'))['timeframe'] == 'M15'
    assert clean(dict(chart, timeframe='15'))['timeframe'] == 'M15'
    assert clean(dict(chart, visible_text='Price 15\nTP15'))['timeframe'] is None


@pytest.mark.parametrize('text,reason', [('Gold TP1 hit','Trade update, not a new signal'),
    ('Hello everyone','Not a trading signal')])
def test_add_input_one_reason(text, reason):
    item = clean({})
    assert verify(item, source_text=text) == [reason]
    assert ai_engine.plan_output(dict(input_text=text, image=None, reconstruct_chart=True), item, [reason]) == ('text',text)


def test_manual_verified_draft_and_original():
    text = 'Gold looking good, wait for a dip to 2650 and buy there. Protect below 2642.'
    job = dict(input_text=text, image=None, reconstruct_chart=False)
    item = clean(dict(is_trading_signal=True, symbol='Gold', direction='BUY', entry_price='2650', stop_loss='2642'))
    assert not verify(item, source_text=text)
    kind, draft = ai_engine.plan_output(job, item)
    assert kind == 'text' and draft.endswith('Original text\n' + text)
    assert 'XAUUSD | BUY SIGNAL' in draft and 'Entry: 2650' in draft and 'Stop Loss: 2642' in draft
    long_text = text + ' details' * 800
    assert ai_engine.plan_output(dict(job, input_text=long_text), item)[1].endswith(long_text)
    item['entry_price'] = '2700'
    assert ai_engine.plan_output(job, item, verify(item, source_text=text)) == ('text', text)
