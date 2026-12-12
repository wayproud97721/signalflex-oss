"""Owner-only endpoints for AI connections: add, edit, test, choose primary and
fallbacks, delete, and read the call log, status history and cost totals."""
import asyncio
import re
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from signalflex import ai_connections as store
from signalflex.auth import require_owner
from signalflex.ai_provider import (
    FORBIDDEN_HEADERS, GENERIC_MODEL_PATTERN, KeyRejected, ProviderError,
    provider_for_connection, validate_base_url,
)

router = APIRouter()
Provider = Literal['gemini', 'openai', 'anthropic', 'openrouter', 'custom']
HEADER_NAME = r'[A-Za-z0-9][A-Za-z0-9\-]{0,63}'


def clean_headers(value):
    if value is None:
        return None
    if len(value) > 10:
        raise ValueError('Up to 10 extra headers are supported')
    out = {}
    for name, header in value.items():
        name, header = name.strip(), str(header).strip()
        if not re.fullmatch(HEADER_NAME, name) or name.lower() in FORBIDDEN_HEADERS:
            raise ValueError(f'Header "{name}" is not allowed')
        if not header or len(header) > 500 or any(c in header for c in '\r\n'):
            raise ValueError(f'Header "{name}" needs a single-line value up to 500 characters')
        out[name] = header
    return out


class AccessFields(BaseModel):
    api_key: SecretStr | None = None
    base_url: str | None = Field(default=None, max_length=300)
    api_format: Literal['openai', 'anthropic'] | None = None
    auth_style: Literal['default', 'bearer', 'x-api-key', 'both', 'api-key'] | None = None
    extra_headers: dict[str, str] | None = None

    @field_validator('api_key')
    @classmethod
    def plausible_key(cls, value):
        if value is not None:
            key = value.get_secret_value().strip()
            if key and (len(key) < 8 or len(key) > 500 or any(c.isspace() for c in key)):
                raise ValueError('This does not look like an API key (no spaces, 8-500 characters)')
        return value

    @field_validator('extra_headers')
    @classmethod
    def headers(cls, value):
        return clean_headers(value)

    @field_validator('base_url')
    @classmethod
    def base(cls, value):
        return validate_base_url(value) if value and value.strip() else None


class ModelLookup(AccessFields):
    model_config = {'extra': 'forbid'}

    provider: Provider
    connection_id: int | None = Field(default=None, gt=0, le=2**63 - 1)


class ConnectionFields(AccessFields):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    model: str | None = Field(default=None, pattern=GENERIC_MODEL_PATTERN)
    price_input_per_mtok: float | None = Field(default=None, ge=0, le=100000)
    price_output_per_mtok: float | None = Field(default=None, ge=0, le=100000)
    clear_prices: bool = False
    free_tier: bool | None = None

class ConnectionCreate(ConnectionFields):
    provider: Provider
    name: str = Field(min_length=1, max_length=80)
    model: str = Field(pattern=GENERIC_MODEL_PATTERN)
    api_key: SecretStr
    role: Literal['primary', 'fallback', 'off'] = 'off'

    @model_validator(mode='after')
    def custom_needs_url(self):
        if not self.api_key.get_secret_value().strip():
            raise ValueError('Paste the API key')
        if self.free_tier and self.provider != 'gemini':
            raise ValueError('Free-tier-only eligibility is available for Google Gemini connections only')
        if self.provider == 'custom' and not self.base_url:
            raise ValueError('A custom connection needs the base URL from your supplier')
        return self


class RoleInput(BaseModel):
    role: Literal['primary', 'fallback', 'off']


class OrderInput(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=50)


async def row_or_404(pool, connection_id):
    row = await pool.fetchrow('SELECT * FROM ai_connections WHERE id=$1', connection_id)
    if not row:
        raise HTTPException(404, 'AI connection not found')
    return row


def unique_violation(error):
    if type(error).__name__ == 'UniqueViolationError':
        raise HTTPException(409, 'Another connection already has this name') from None
    raise error


async def after_change(request, pool):
    """A changed connection is a fresh start: lift an engine pause caused by a bad key or quota."""
    from signalflex import ai_engine
    state = await ai_engine.runtime_state(pool)
    if state.get('pause_reason') in ('api_key', 'quota'):
        await ai_engine.update_state(pool, paused_until=None, pause_reason=None)
        await ai_engine.resolve_alert(pool, 'ai_processing_failed')
        await ai_engine.resolve_alert(pool, 'ai_quota_exhausted')
    wake = getattr(request.app.state, 'ai_wake', None)
    if wake:
        wake.set()


async def overview(pool):
    await store.import_legacy_key(pool)
    rows = await pool.fetch("SELECT * FROM ai_connections ORDER BY role='primary' DESC, role='fallback' DESC, fallback_rank, id")
    return {'connections': [store.public(r) for r in rows], 'presets': store.PRESETS,
        'usage': await store.usage_summary(pool), 'events': await store.recent_events(pool, 30)}


@router.get('/ai/connections')
async def list_connections(request: Request):
    return await overview(request.app.state.pool)


def check_gateway_change(row, body, saved):
    if row['provider'] != 'custom' or not body.base_url or body.base_url == row['base_url']:
        return
    if not body.api_key or not body.api_key.get_secret_value().strip():
        raise HTTPException(422, 'Enter a new key for the new gateway address.')
    if saved.get('extra_headers') and body.extra_headers is None:
        raise HTTPException(422, 'Replace or clear saved headers before changing the gateway address.')


@router.post('/ai/connections/models')
async def discover_models(body: ModelLookup, request: Request):
    """Read the provider catalog without saving, testing a prompt or changing routing."""
    require_owner(request)
    row, saved = {}, {}
    if body.connection_id is not None:
        row = dict(await row_or_404(request.app.state.pool, body.connection_id))
        if row['provider'] != body.provider:
            raise HTTPException(409, 'Reopen the saved provider and try again.')
        saved = store.secret_of(row)
        check_gateway_change(row, body, saved)

    custom = body.provider == 'custom'
    base = body.base_url or row.get('base_url')
    if custom:
        if not base:
            raise HTTPException(422, 'Enter the gateway base URL.')
        try:
            base = validate_base_url(base)
        except ValueError:
            raise HTTPException(422, 'Enter a valid public HTTPS gateway URL.') from None
    elif body.base_url or body.api_format or body.auth_style:
        raise HTTPException(422, 'Only custom providers support gateway settings.')

    key = body.api_key.get_secret_value().strip() if body.api_key else saved.get('api_key')
    if not key:
        raise HTTPException(422, 'Enter an API key.')
    headers = body.extra_headers if body.extra_headers is not None else saved.get('extra_headers') or {}
    config = {
        'provider': body.provider, 'api_key': key, 'extra_headers': headers,
        'base_url': base if custom else None,
        'api_format': body.api_format or row.get('api_format') or store.PRESETS[body.provider]['api_format'],
        'auth_style': body.auth_style or row.get('auth_style'),
    }
    try:
        async with asyncio.timeout(10):
            models = await provider_for_connection(config).list_models()
    except KeyRejected:
        raise HTTPException(422, 'Check the API key and model list permissions.') from None
    except ProviderError as error:
        if error.http_status in (404, 405, 501):
            return {'models': []}
        raise HTTPException(502, 'Model list unavailable. Check the provider settings or enter a model ID.') from None
    except TimeoutError:
        raise HTTPException(504, 'Model lookup timed out. Try again or enter a model ID.') from None
    except Exception:
        # A malformed upstream reply can carry credentials. Never echo it.
        raise HTTPException(502, 'Could not read the provider model list.') from None

    # Return only usable, unique identifiers, never arbitrary metadata or echoed keys.
    protected = [v for v in (key, *headers.values()) if v]
    ids = set()
    for item in models:
        name = item.get('id') if isinstance(item, dict) else None
        if not isinstance(name, str) or not re.fullmatch(GENERIC_MODEL_PATTERN, name):
            continue
        if any(secret in name for secret in protected):
            continue
        ids.add(name)
        if len(ids) >= 2000:
            break
    return {'models': sorted(ids)}


@router.post('/ai/connections', status_code=201)
async def create_connection(body: ConnectionCreate, request: Request):
    pool = request.app.state.pool
    preset = store.PRESETS[body.provider]
    api_format = body.api_format if body.provider == 'custom' and body.api_format else preset['api_format']
    key = body.api_key.get_secret_value().strip()
    headers = (body.extra_headers or {}) if body.provider != 'gemini' else {}
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock($1)', store.LOCK)
            role = body.role
            if role == 'off' and not await conn.fetchval("SELECT EXISTS(SELECT 1 FROM ai_connections WHERE role='primary')"):
                role = 'primary'  # the first connection becomes the one in use
            if role == 'primary':
                await conn.execute("UPDATE ai_connections SET role='fallback',updated_at=now() WHERE role='primary'")
            rank = await conn.fetchval('SELECT coalesce(max(fallback_rank),0)+1 FROM ai_connections')
            try:
                row = await conn.fetchrow("""INSERT INTO ai_connections(name,provider,api_format,base_url,auth_style,model,secret,key_hint,
                    header_names,role,fallback_rank,price_input_per_mtok,price_output_per_mtok)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) RETURNING *""",
                    body.name.strip(), body.provider, api_format, body.base_url if body.provider == 'custom' else None,
                    body.auth_style or 'default', body.model.strip(), store.seal(key, headers, free_tier=body.free_tier or False), store.masked(key), sorted(headers),
                    role, rank, body.price_input_per_mtok, body.price_output_per_mtok)
            except Exception as error:
                unique_violation(error)
            await conn.execute("INSERT INTO ai_connection_events(connection_id,connection_name,kind,message) VALUES($1,$2,'created',$3)",
                row['id'], row['name'], f"{preset['label']} · {row['model']} · {role}")
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','ai_connection_created')")
    await after_change(request, pool)
    return store.public(row)


@router.put('/ai/connections/{connection_id}')
async def update_connection(connection_id: int, body: ConnectionFields, request: Request):
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock($1)', store.LOCK)
            row = await row_or_404(conn, connection_id)
            secret = store.secret_of(row)
            check_gateway_change(row, body, secret)
            if body.free_tier and row['provider'] != 'gemini':
                raise HTTPException(422, 'Free-tier-only eligibility is available for Google Gemini connections only')
            changes, notes = {}, []
            if body.name is not None and body.name.strip() != row['name']:
                changes['name'] = body.name.strip()
                notes.append('name')
            if body.model is not None and body.model.strip() != row['model']:
                changes['model'] = body.model.strip()
                notes.append('model ' + changes['model'])
            if row['provider'] == 'custom':
                for field in ('base_url', 'api_format', 'auth_style'):
                    value = getattr(body, field)
                    if value is not None and value != row[field]:
                        changes[field] = value
                        notes.append(field.replace('_', ' '))
            key_changed = body.api_key is not None and body.api_key.get_secret_value().strip()
            if key_changed:
                secret['api_key'] = body.api_key.get_secret_value().strip()
                changes['key_hint'] = store.masked(secret['api_key'])
                notes.append('API key')
            if body.extra_headers is not None and row['provider'] != 'gemini':
                secret['extra_headers'] = body.extra_headers
                changes['header_names'] = sorted(body.extra_headers)
                notes.append('extra headers')
            if body.free_tier is not None:
                secret['free_tier'] = body.free_tier
                notes.append('free-tier eligibility')
            elif key_changed:
                # A new key may belong to another billing project: attest again.
                secret['free_tier'] = False
            if key_changed or body.extra_headers is not None or body.free_tier is not None:
                changes['secret'] = store.seal(secret.get('api_key', ''), secret.get('extra_headers') or {},
                    free_tier=secret.get('free_tier', False))
            if body.clear_prices:
                changes['price_input_per_mtok'] = changes['price_output_per_mtok'] = None
                notes.append('prices cleared')
            elif body.price_input_per_mtok is not None or body.price_output_per_mtok is not None:
                changes['price_input_per_mtok'] = body.price_input_per_mtok
                changes['price_output_per_mtok'] = body.price_output_per_mtok
                notes.append('prices')
            if not changes:
                return store.public(row)
            if {'model', 'base_url', 'api_format', 'auth_style', 'key_hint', 'header_names'} & changes.keys():
                # Settings that decide whether calls work: the old status no longer applies.
                changes.update(status='untested', status_message=None, consecutive_failures=0, paused_until=None)
            sets = ', '.join(f'{name}=${i}' for i, name in enumerate(changes, 2))
            try:
                row = await conn.fetchrow(f'UPDATE ai_connections SET {sets}, updated_at=now() WHERE id=$1 RETURNING *',
                    connection_id, *changes.values())
            except Exception as error:
                unique_violation(error)
            await conn.execute("INSERT INTO ai_connection_events(connection_id,connection_name,kind,message) VALUES($1,$2,'updated',$3)",
                row['id'], row['name'], 'Changed: ' + ', '.join(notes))
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','ai_connection_updated')")
    await after_change(request, pool)
    return store.public(row)


@router.put('/ai/connections/{connection_id}/role')
async def set_role(connection_id: int, body: RoleInput, request: Request):
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock($1)', store.LOCK)
            row = await row_or_404(conn, connection_id)
            if body.role == 'primary' and row['role'] != 'primary':
                await conn.execute("UPDATE ai_connections SET role='fallback',updated_at=now() WHERE role='primary'")
            row = await conn.fetchrow("UPDATE ai_connections SET role=$2,updated_at=now() WHERE id=$1 RETURNING *", connection_id, body.role)
            await conn.execute("INSERT INTO ai_connection_events(connection_id,connection_name,kind,message) VALUES($1,$2,'role_changed',$3)",
                row['id'], row['name'], {'primary': 'Now the primary connection', 'fallback': 'Now a fallback', 'off': 'Not used'}[body.role])
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','ai_connection_role')")
    await after_change(request, pool)
    return await overview(pool)


@router.put('/ai/connection-order')
async def set_order(body: OrderInput, request: Request):
    """Fallback order: the first id is tried first after the primary."""
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock($1)', store.LOCK)
            for rank, connection_id in enumerate(dict.fromkeys(body.ids), 1):
                await conn.execute('UPDATE ai_connections SET fallback_rank=$2 WHERE id=$1', connection_id, rank)
    return await overview(pool)


@router.delete('/ai/connections/{connection_id}')
async def delete_connection(connection_id: int, request: Request):
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock($1)', store.LOCK)
            row = await row_or_404(conn, connection_id)
            await conn.execute("INSERT INTO ai_connection_events(connection_id,connection_name,kind,message) VALUES(NULL,$1,'deleted',$2)",
                row['name'], f"Deleted (was {row['role']}). Its call history is kept.")
            await conn.execute('DELETE FROM ai_connections WHERE id=$1', connection_id)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','ai_connection_deleted')")
    return await overview(pool)


@router.post('/ai/connections/{connection_id}/test')
async def test_connection(connection_id: int, request: Request):
    pool = request.app.state.pool
    await row_or_404(pool, connection_id)
    result = await store.test(pool, connection_id)
    if result['ok']:
        await after_change(request, pool)
    row = await row_or_404(pool, connection_id)
    return {'result': result, 'connection': store.public(row)}


@router.get('/ai/calls')
async def calls(request: Request, connection_id: int | None = None, errors: bool = False, limit: int = 50):
    return {'calls': await store.recent_calls(request.app.state.pool, limit, connection_id, errors)}


@router.get('/ai/connection-events')
async def events(request: Request, connection_id: int | None = None, limit: int = 50):
    return {'events': await store.recent_events(request.app.state.pool, limit, connection_id)}
