"""Saved AI connections, fallback between them, and a log of every AI call.

The engine asks `generate_json(pool, prompt, schema, ...)` and this module picks
the primary connection, falls back through the ordered fallbacks when the
primary fails, and records each attempt in `ai_calls` (tokens, actual cost,
latency, the provider's exact error) and each status change in
`ai_connection_events` (failed, recovered, tested, edited). API keys and extra
headers are stored encrypted with the application key and never returned.
"""
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from contextvars import ContextVar
from decimal import Decimal
from signalflex.secrets import decrypt, encrypt
from signalflex.ai_examples import prepare_prompt
from signalflex.ai_provider import (DEFAULT_MODEL, KeyRejected, ProviderError, ProviderUnavailable,
    QuotaExhausted, provider_for_connection, suggest_model)

current_job = ContextVar('current_job', default=None)
CALL_TIMEOUT = 120
# A busy provider (HTTP 503/529 "high demand", overloaded) is retried on the same
# connection after these pauses before the next fallback connection is tried.
BUSY_RETRY_DELAYS = (4, 12)
# When another connection can answer, the earlier one gets no retries and at most this
# many seconds: any error or a slow answer moves on to the next connection at once.
FAST_FALLBACK_SECONDS = 5
RETENTION_DAYS = 90
LOCK = 78241032
TEST_SCHEMA = {'type': 'OBJECT', 'properties': {'ok': {'type': 'BOOLEAN'}}, 'required': ['ok']}
TEST_PROMPT = 'This is a connection test. Reply with {"ok": true}.'

PRESETS = {
    'gemini': {'label': 'Google Gemini', 'api_format': 'gemini', 'base_url': None, 'model': DEFAULT_MODEL,
        'key_url': 'https://aistudio.google.com/apikey', 'key_hint': 'Google AI Studio key'},
    'openai': {'label': 'OpenAI (official)', 'api_format': 'openai', 'base_url': 'https://api.openai.com/v1', 'model': '',
        'key_url': 'https://platform.openai.com/api-keys', 'key_hint': 'sk-...'},
    'anthropic': {'label': 'Anthropic Claude (official)', 'api_format': 'anthropic', 'base_url': 'https://api.anthropic.com',
        'model': 'claude-haiku-5-5', 'key_url': 'https://console.anthropic.com/settings/keys', 'key_hint': 'sk-ant-...'},
    'openrouter': {'label': 'OpenRouter', 'api_format': 'openai', 'base_url': 'https://openrouter.ai/api/v1', 'model': '',
        'key_url': 'https://openrouter.ai/settings/keys', 'key_hint': 'sk-or-...'},
    'custom': {'label': 'Custom gateway / reseller', 'api_format': 'openai', 'base_url': '', 'model': '',
        'key_url': None, 'key_hint': 'Key from your supplier'},
}
# Anthropic list prices, USD per million tokens (input, output), used only when the
# owner has not entered prices. Editable per connection on the AI page.
ANTHROPIC_LIST_PRICES = {
    'claude-fable-5-2': (8, 40), 'claude-fable-5-1': (10, 50), 'claude-fable-5': (10, 50), 'claude-opus-5-5': (4, 20),
    'claude-opus-5': (5, 25), 'claude-opus-4-8': (5, 25), 'claude-opus-4-7': (5, 25), 'claude-opus-4-6': (5, 25),
    'claude-sonnet-5-5': (2, 10), 'claude-sonnet-5': (2, 10), 'claude-sonnet-4-6': (3, 15), 'claude-haiku-5-5': (0.1, 0.5),
    'claude-haiku-4-5': (1, 5)}


def masked(key):
    return ('•' * 8 + key[-4:]) if key and len(key) > 8 else ('••••' if key else '')


def now():
    return datetime.now(timezone.utc)


def iso(value):
    return value.isoformat() if value else None


def number(value):
    return float(value) if isinstance(value, Decimal) else value


def secret_of(row):
    try:
        return json.loads(decrypt(row['secret']))
    except Exception:  # rotated application key: treat as missing so the owner re-enters it
        return {'api_key': '', 'extra_headers': {}}


def with_secret(row):
    secret = secret_of(row)
    return {**dict(row), 'api_key': secret.get('api_key', ''), 'extra_headers': secret.get('extra_headers') or {},
        'auth_style': None if row['auth_style'] == 'default' else row['auth_style']}


def seal(api_key, extra_headers, *, free_tier=False):
    return encrypt(json.dumps({'api_key': api_key, 'extra_headers': extra_headers or {}, 'free_tier': bool(free_tier)}))


def free_tier_eligible(row):
    # An owner attestation, not an API-side billing guarantee. Never infer this
    # from a model name, zero entered prices, or a successful provider response.
    return row['provider'] == 'gemini' and secret_of(row).get('free_tier') is True



def public(row):
    models = row['models'] if not isinstance(row['models'], str) else json.loads(row['models'])
    prices = effective_prices(row)
    return {'id': row['id'], 'name': row['name'], 'provider': row['provider'], 'provider_label': PRESETS[row['provider']]['label'],
        'api_format': row['api_format'], 'base_url': row['base_url'] or PRESETS[row['provider']]['base_url'],
        'auth_style': row['auth_style'], 'model': row['model'], 'key_masked': row['key_hint'], 'header_names': list(row['header_names']),
        'role': row['role'], 'fallback_rank': row['fallback_rank'], 'free_tier': free_tier_eligible(row),
        'price_input_per_mtok': number(row['price_input_per_mtok']), 'price_output_per_mtok': number(row['price_output_per_mtok']),
        'effective_price': prices and {'input': prices[0], 'output': prices[1], 'source': prices[2]},
        'status': row['status'], 'status_message': row['status_message'], 'last_checked_at': iso(row['last_checked_at']),
        'last_ok_at': iso(row['last_ok_at']), 'last_error_at': iso(row['last_error_at']), 'last_latency_ms': row['last_latency_ms'],
        'consecutive_failures': row['consecutive_failures'], 'paused_until': iso(row['paused_until']),
        'models': models[:300], 'created_at': iso(row['created_at']), 'updated_at': iso(row['updated_at'])}


def effective_prices(row, model=None):
    """(input, output, source) USD per million tokens, or None when unknown."""
    model = model or row['model']
    if row['price_input_per_mtok'] is not None and row['price_output_per_mtok'] is not None:
        return float(row['price_input_per_mtok']), float(row['price_output_per_mtok']), 'your price'
    models = row['models'] if not isinstance(row['models'], str) else json.loads(row['models'])
    for item in models or []:
        if isinstance(item, dict) and item.get('id') == model and item.get('price_input_per_mtok') is not None:
            return float(item['price_input_per_mtok']), float(item.get('price_output_per_mtok') or 0), 'provider price list'
    if row['provider'] == 'anthropic':
        base = next((k for k in sorted(ANTHROPIC_LIST_PRICES, key=len, reverse=True) if model.startswith(k)), None)
        if base:
            return *ANTHROPIC_LIST_PRICES[base], 'Anthropic list price'
    return None


def cost_of(row, usage):
    if usage.get('cost_usd') is not None:
        return Decimal(str(usage['cost_usd'])), 'provider'
    # The free router may report the resolved model without the free suffix.
    # A charge explicitly reported by the provider always wins above.
    if row['provider'] == 'openrouter':
        requested = row['model'].strip().lower()
        if requested == 'openrouter/free' or requested.endswith(':free'):
            return Decimal(0), 'price'
    prices = effective_prices(row, usage.get('model'))
    if not prices:
        return None, 'unknown'
    value = (Decimal(usage.get('input_tokens', 0)) * Decimal(str(prices[0])) + Decimal(usage.get('output_tokens', 0)) * Decimal(str(prices[1]))) / 1_000_000
    return value, 'price'


async def event(pool, row, kind, message=None):
    await pool.execute('INSERT INTO ai_connection_events(connection_id,connection_name,kind,message) VALUES($1,$2,$3,$4)',
        row['id'], row['name'], kind, (message or '')[:600] or None)


def describe(error):
    return str(error)[:600] or type(error).__name__


async def record_success(pool, row, usage, latency_ms, *, purpose, fallback=False, is_test=False, example_ids=()):
    cost, source = cost_of(row, usage)
    await pool.execute("""INSERT INTO ai_calls(connection_id,connection_name,provider,model,purpose,ok,is_test,fallback,input_tokens,
        output_tokens,cost_usd,cost_source,latency_ms,example_ids,job_id) VALUES($1,$2,$3,$4,$5,true,$6,$7,$8,$9,$10,$11,$12,$13,$14)""",
        row['id'], row['name'], row['provider'], str(usage.get('model') or row['model'])[:150], purpose, is_test, fallback,
        int(usage.get('input_tokens', 0)), int(usage.get('output_tokens', 0)), cost, source, latency_ms, list(example_ids), current_job.get())
    await pool.execute("""UPDATE ai_connections SET status='ok',status_message=NULL,last_checked_at=now(),last_ok_at=now(),
        last_latency_ms=$2,consecutive_failures=0,paused_until=NULL WHERE id=$1""", row['id'], latency_ms)
    if row['status'] in ('error', 'quota', 'unavailable'):
        await event(pool, row, 'recovered', f"Working again after {row['consecutive_failures']} failed call(s). Last error was: {row['status_message'] or 'unknown'}")
    return {'connection_id': row['id'], 'connection_name': row['name'], 'provider': row['provider'],
        'model': str(usage.get('model') or row['model']), 'input_tokens': int(usage.get('input_tokens', 0)),
        'output_tokens': int(usage.get('output_tokens', 0)), 'cost_usd': float(cost) if cost is not None else None,
        'cost_source': source, 'latency_ms': latency_ms, 'fallback': fallback}


async def record_failure(pool, row, error, latency_ms, *, purpose, fallback=False, is_test=False, example_ids=()):
    message = describe(error)
    await pool.execute("""INSERT INTO ai_calls(connection_id,connection_name,provider,model,purpose,ok,is_test,fallback,error_kind,
        error_message,http_status,latency_ms,example_ids,job_id) VALUES($1,$2,$3,$4,$5,false,$6,$7,$8,$9,$10,$11,$12,$13)""",
        row['id'], row['name'], row['provider'], row['model'], purpose, is_test, fallback, getattr(error, 'kind', 'rejected'),
        message, getattr(error, 'http_status', None), latency_ms, list(example_ids), current_job.get())
    status = {'quota': 'quota', 'unavailable': 'unavailable'}.get(getattr(error, 'kind', ''), 'error')
    paused = error.resume_at if isinstance(error, QuotaExhausted) else None
    await pool.execute("""UPDATE ai_connections SET status=$2,status_message=$3,last_checked_at=now(),last_error_at=now(),
        consecutive_failures=consecutive_failures+1,paused_until=$4 WHERE id=$1""", row['id'], status, message, paused)
    if not is_test and (row['status'] not in ('error', 'quota', 'unavailable') or row['status_message'] != message):
        await event(pool, row, 'error', message)


async def chain(pool, *, free_only=False, connection_id=None):
    rows = await pool.fetch("""SELECT * FROM ai_connections WHERE role IN ('primary','fallback')
        ORDER BY role='primary' DESC, fallback_rank, id""")
    if connection_id is not None:
        rows = [r for r in rows if r['id'] == connection_id]
    if free_only:
        rows = [r for r in rows if free_tier_eligible(r)]
    current = now()
    return [r for r in rows if not r['paused_until'] or r['paused_until'] <= current], rows


async def ready(pool, *, free_only=False, connection_id=None):
    """True when the selected route has a configured connection."""
    if free_only or connection_id is not None:
        _, configured = await chain(pool, free_only=free_only, connection_id=connection_id)
        return bool(configured)
    return bool(await pool.fetchval("SELECT EXISTS(SELECT 1 FROM ai_connections WHERE role='primary')"))


async def primary(pool):
    return await pool.fetchrow("SELECT * FROM ai_connections WHERE role='primary'")


async def attempt(pool, row, prompt, schema, image, mime, *, purpose, fallback=False, is_test=False, provider_factory=None,
        fast=False):
    """One connection; a busy answer is retried a couple of times, unless `fast` (another
    connection is waiting) or a test."""
    delays = () if is_test or fast else BUSY_RETRY_DELAYS
    for index in range(len(delays) + 1):
        try:
            return await attempt_once(pool, row, prompt, schema, image, mime, purpose=purpose, fallback=fallback,
                is_test=is_test, provider_factory=provider_factory, timeout=FAST_FALLBACK_SECONDS if fast else None)
        except ProviderUnavailable as error:
            if index >= len(delays) or getattr(error, 'timed_out', False):
                raise
            await asyncio.sleep(delays[index])
            row = await pool.fetchrow('SELECT * FROM ai_connections WHERE id=$1', row['id']) or row


async def attempt_once(pool, row, prompt, schema, image, mime, *, purpose, fallback=False, is_test=False, provider_factory=None,
        timeout=None):
    started = time.monotonic()
    limit = timeout or (25 if is_test else CALL_TIMEOUT)
    prompt, example_ids = prepare_prompt(prompt, schema, purpose, is_test)
    try:
        provider = (provider_factory or provider_for_connection)(with_secret(row))
        data, usage = await asyncio.wait_for(provider.generate_json(row['model'], prompt, schema, image, mime),
            limit)
    except TimeoutError:
        error = ProviderUnavailable(f"{row['name']} did not answer within {limit} seconds.")
        error.timed_out = True
        await record_failure(pool, row, error, int((time.monotonic() - started) * 1000), purpose=purpose, fallback=fallback, is_test=is_test, example_ids=example_ids)
        raise error from None
    except ProviderError as error:
        if example_ids:
            # Some gateways echo submitted text in errors. Do not retain the submitted pairs.
            error.args = (f'Provider error ({error.kind}) while reading a post with examples.',)
            error.provider_message = None
        await record_failure(pool, row, error, int((time.monotonic() - started) * 1000), purpose=purpose, fallback=fallback, is_test=is_test, example_ids=example_ids)
        raise
    info = await record_success(pool, row, usage, int((time.monotonic() - started) * 1000), purpose=purpose, fallback=fallback, is_test=is_test, example_ids=example_ids)
    return data, info


def combined(errors):
    """One error for the engine: quota waits for the earliest reset, a busy service
    retries, otherwise the primary's own error. The text lists every attempt."""
    text = ' | '.join(f"{row['name']}: {describe(error)}" for row, error in errors)[:900]
    quotas = [e for _, e in errors if isinstance(e, QuotaExhausted)]
    if quotas and len(quotas) == len(errors):
        error = QuotaExhausted(min(e.resume_at for e in quotas), quotas[0].scope, quotas[0].tier)
    elif any(isinstance(e, (ProviderUnavailable, QuotaExhausted)) for _, e in errors):
        error = ProviderUnavailable(text)
    else:
        first = errors[0][1]
        error = type(first)(text) if not isinstance(first, QuotaExhausted) else ProviderUnavailable(text)
    error.args = (text,)
    error.http_status = getattr(errors[0][1], 'http_status', None)
    return error


async def generate_json(pool, prompt, schema, image=None, mime=None, *, purpose='extraction', provider_factory=None, free_only=False, connection_id=None):
    """Call the primary connection, then each fallback in order, until one answers.
    Returns (data, info) where info names the connection, model, tokens and cost."""
    usable, configured = await chain(pool, free_only=free_only, connection_id=connection_id)
    if not configured and connection_id is not None and not free_only:
        raise KeyRejected('The selected AI connection is missing or disabled. Choose an enabled connection; no other provider will be used automatically.')
    if not configured and free_only:
        raise KeyRejected('No enabled Gemini connection is confirmed as free tier. Edit a Gemini connection and confirm its project has billing disabled.')
    if not configured:
        raise KeyRejected('No AI connection is set as primary. Add one under AI engine, Connections.')
    if not usable:
        paused = min(r['paused_until'] for r in configured)
        error = QuotaExhausted(paused, 'all connections paused')
        error.args = (f'Every AI connection is paused by its provider\'s rate limit until {paused.isoformat()}.',)
        raise error
    errors = []
    for index, row in enumerate(usable):
        try:
            data, info = await attempt(pool, row, prompt, schema, image, mime, purpose=purpose, fallback=index > 0,
                provider_factory=provider_factory, fast=index < len(usable) - 1)
        except ProviderError as error:
            errors.append((row, error))
            continue
        if index:
            await event(pool, row, 'fallback_used', 'Answered after ' + ', '.join(r['name'] for r, _ in errors) + ' failed.')
        return data, info
    raise combined(errors)


class GatewayProvider:
    """Adapter so the engine can use saved connections like a single provider.
    The `model` argument is ignored: each connection has its own model."""

    def __init__(self, pool, purpose='extraction', provider_factory=None, *, free_only=False, connection_id=None):
        self.pool, self.purpose, self.provider_factory = pool, purpose, provider_factory
        self.last_info = None
        self.free_only = free_only
        self.connection_id = connection_id

    async def generate_json(self, model, prompt, schema, image=None, mime=None, purpose=None):
        data, info = await generate_json(self.pool, prompt, schema, image, mime, purpose=purpose or self.purpose,
            provider_factory=self.provider_factory, free_only=self.free_only, connection_id=self.connection_id)
        self.last_info = info
        return data, {'input_tokens': info['input_tokens'], 'output_tokens': info['output_tokens'], 'model': info['model'],
            'connection': info['connection_name'], 'cost_usd': info['cost_usd']}


async def test(pool, connection_id, *, provider_factory=None):
    """List the key's models (when the service offers a list) and make one tiny call."""
    row = await pool.fetchrow('SELECT * FROM ai_connections WHERE id=$1', connection_id)
    if not row:
        return None
    result = {'ok': False, 'stage': 'list_models', 'model': row['model'], 'models_count': None, 'model_listed': None,
        'suggested_model': None, 'error': None, 'error_kind': None, 'http_status': None, 'provider_message': None,
        'list_error': None, 'latency_ms': None, 'input_tokens': 0, 'output_tokens': 0, 'cost_usd': None, 'cost_source': None}
    try:
        provider = (provider_factory or provider_for_connection)(with_secret(row))
    except ProviderError as error:
        result['error'], result['error_kind'] = describe(error), error.kind
        await record_failure(pool, row, error, 0, purpose='test', is_test=True)
        await event(pool, row, 'test_failed', result['error'])
        return result
    try:
        models = await asyncio.wait_for(provider.list_models(), 20)
        ids = [m['id'] for m in models]
        result['models_count'], result['model_listed'] = len(ids), row['model'] in ids if ids else None
        if row['provider'] == 'gemini' and not result['model_listed']:
            result['suggested_model'] = suggest_model(models)
        await pool.execute('UPDATE ai_connections SET models=$2::jsonb WHERE id=$1', row['id'], json.dumps(models[:500]))
        row = await pool.fetchrow('SELECT * FROM ai_connections WHERE id=$1', connection_id)
    except (ProviderError, TimeoutError) as error:
        # Many gateways have no model list; the real test is the call below.
        result['list_error'] = describe(error) if isinstance(error, ProviderError) else 'The model list did not load in time.'
    result['stage'] = 'generate'
    try:
        data, info = await attempt(pool, row, TEST_PROMPT, TEST_SCHEMA, None, None, purpose='test', is_test=True,
            provider_factory=lambda _: provider)
    except ProviderError as error:
        result.update(error=describe(error), error_kind=error.kind, http_status=error.http_status, provider_message=error.provider_message)
        if isinstance(error, QuotaExhausted):
            result['resume_at'] = iso(error.resume_at)
        await event(pool, row, 'test_failed', result['error'])
        return result
    result.update(ok=True, answer=data, **{k: info[k] for k in ('latency_ms', 'input_tokens', 'output_tokens', 'cost_usd', 'cost_source')},
        answered_model=info['model'])
    await event(pool, row, 'test_ok', f"{info['model']} answered in {info['latency_ms']} ms.")
    return result


def dhaka_midnight():
    local = now() + timedelta(hours=6)
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(hours=6)


async def usage_summary(pool):
    periods = {'today': dhaka_midnight(), 'last_7_days': now() - timedelta(days=7), 'last_30_days': now() - timedelta(days=30),
        'all_time': datetime(2000, 1, 1, tzinfo=timezone.utc)}
    totals = {}
    for name, since in periods.items():
        r = await pool.fetchrow("""SELECT count(*) FILTER (WHERE NOT is_test) calls, count(*) FILTER (WHERE ok AND NOT is_test) succeeded,
            count(*) FILTER (WHERE NOT ok AND NOT is_test) failed, count(*) FILTER (WHERE is_test) tests,
            coalesce(sum(input_tokens),0) input_tokens, coalesce(sum(output_tokens),0) output_tokens,
            coalesce(sum(cost_usd),0) cost_usd, count(*) FILTER (WHERE ok AND cost_source='unknown') unpriced
            FROM metric_ai_calls WHERE at>=$1""", since)
        totals[name] = {k: number(v) for k, v in dict(r).items()}
    per = await pool.fetch("""SELECT connection_id, connection_name, provider, model, count(*) calls, count(*) FILTER (WHERE ok) succeeded,
        count(*) FILTER (WHERE NOT ok) failed, coalesce(sum(input_tokens),0) input_tokens, coalesce(sum(output_tokens),0) output_tokens,
        coalesce(sum(cost_usd),0) cost_usd FROM metric_ai_calls WHERE at>=now()-interval '30 days'
        GROUP BY connection_id, connection_name, provider, model ORDER BY cost_usd DESC, calls DESC LIMIT 50""")
    # The 30-day model breakdown is capped and cannot represent today's spend.
    daily = await pool.fetch("""SELECT connection_id, coalesce(sum(cost_usd),0) cost_usd,
        count(*) FILTER (WHERE ok AND cost_source='unknown') unpriced
        FROM metric_ai_calls WHERE at>=$1 GROUP BY connection_id ORDER BY connection_id""", periods['today'])
    return {'totals': totals,
        'today_by_connection': [{k: number(v) for k, v in dict(r).items()} for r in daily],
        'by_connection': [{k: number(v) for k, v in dict(r).items()} for r in per], 'spending_limit': None}


async def recent_calls(pool, limit=50, connection_id=None, only_errors=False):
    rows = await pool.fetch("""SELECT * FROM ai_calls WHERE ($1::bigint IS NULL OR connection_id=$1) AND (NOT $2 OR NOT ok)
        ORDER BY id DESC LIMIT $3""", connection_id, only_errors, max(1, min(limit, 200)))
    return [{**{k: number(v) for k, v in dict(r).items()}, 'at': iso(r['at'])} for r in rows]


async def recent_events(pool, limit=50, connection_id=None):
    rows = await pool.fetch("""SELECT * FROM ai_connection_events WHERE ($1::bigint IS NULL OR connection_id=$1)
        ORDER BY id DESC LIMIT $2""", connection_id, max(1, min(limit, 200)))
    return [{**dict(r), 'at': iso(r['at'])} for r in rows]


async def prune(pool, days=RETENTION_DAYS):
    # Central retention owns cleanup. Preserve billing and connection history.
    return 0


async def import_legacy_key(pool):
    """Move the single Gemini key from the old AI settings into a saved connection, once."""
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241031)')
            value = await conn.fetchval("SELECT value FROM app_settings WHERE key='ai_config'")
            if not value:
                return False
            config = json.loads(decrypt(value))
            key = (config.get('api_key') or '').strip()
            if not key:
                return False
            if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM ai_connections)'):
                row = await conn.fetchrow("""INSERT INTO ai_connections(name,provider,api_format,model,secret,key_hint,role,models)
                    VALUES('Google Gemini','gemini','gemini',$1,$2,$3,'primary',$4::jsonb) RETURNING *""",
                    config.get('model') or DEFAULT_MODEL, seal(key, {}), masked(key),
                    json.dumps([{'id': m} for m in config.get('models') or [] if isinstance(m, str)][:300]))
                await conn.execute("""INSERT INTO ai_connection_events(connection_id,connection_name,kind,message)
                    VALUES($1,$2,'created','Moved from the earlier single Gemini key setting.')""", row['id'], row['name'])
            config.pop('api_key', None)
            await conn.execute("UPDATE app_settings SET value=$1 WHERE key='ai_config'", encrypt(json.dumps(config)))
            return True
