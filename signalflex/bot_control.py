"""Explicit owner actions for the operational alert bot; never returns tokens."""
import json
import os
import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
import asyncio
from signalflex.settings import operational_settings
from signalflex.secrets import encrypt

router = APIRouter()


class BotName(BaseModel):
    name: str = Field(min_length=1, max_length=64)

    @field_validator('name')
    @classmethod
    def clean_name(cls, value):
        if not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError('Use a nonempty display name without control characters')
        return value.strip()


async def bot_request(token, method, payload=None):
    # Never propagate httpx exceptions: their URL includes the bot credential.
    if not token:
        raise HTTPException(409, 'Save a bot token first')
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            response = await client.post('https://api.telegram.org/bot'+token+'/'+method,
                                         json=payload or {})
        data = response.json()
        if response.status_code == 429 or data.get('error_code') == 429:
            retry = max(1, min(86400, int(data.get('parameters', {}).get('retry_after', 60))))
            raise HTTPException(429, 'Telegram rate limit; wait before trying again',
                                headers={'Retry-After': str(retry)})
        if response.status_code >= 400 or not data.get('ok'):
            raise HTTPException(400, 'Telegram rejected the request; check bot credentials and chat access')
        return data['result']
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, 'Telegram request could not be confirmed; verify status before retrying') from None


def bot_status(config):
    return {'configured': bool(config.get('bot_token')), 'enabled': bool(config.get('enabled')),
            'chat_configured': bool(config.get('chat_id')), 'verified': False}


async def identity(config):
    result = await bot_request(config.get('bot_token'), 'getMe')
    if not isinstance(result, dict) or not result.get('is_bot') or not result.get('id'):
        raise HTTPException(502, 'Telegram returned an invalid bot identity')
    return {**bot_status(config), 'verified': True, 'id': result['id'],
            'username': result.get('username'), 'name': result.get('first_name', '')}


@router.get('/operational/bot')
async def status(request: Request):
    return bot_status((await operational_settings(request.app.state.pool))['telegram'])


@router.post('/operational/bot/verify')
async def verify(request: Request):
    return await identity((await operational_settings(request.app.state.pool))['telegram'])


@router.patch('/operational/bot')
async def rename(body: BotName, request: Request):
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241023)')
            config = (await operational_settings(conn))['telegram']
            await bot_request(config.get('bot_token'), 'setMyName', {'name': body.name})
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','alert_bot_name_updated')")
    return await identity(config)


@router.delete('/operational/bot')
async def disconnect(request: Request):
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241023)')
            config = await operational_settings(conn)
            config['telegram'] = {'enabled': False, 'bot_token': '', 'chat_id': ''}
            await conn.execute("INSERT INTO app_settings(key,value) VALUES('operational_config',$1) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
                               encrypt(json.dumps(config)))
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','alert_bot_disconnected')")
    return bot_status(config['telegram'])


@router.post('/operational/bot/test')
async def test_message(request: Request):
    config = (await operational_settings(request.app.state.pool))['telegram']
    if not config.get('chat_id'):
        raise HTTPException(409, 'Save the alert chat before sending a test')
    result = await bot_request(config.get('bot_token'), 'sendMessage',
        {'chat_id': config['chat_id'], 'text': 'SignalFlex connection test: operational alerts can reach this chat.'})
    return {'sent': True, 'message_id': result.get('message_id')}


@router.post('/operational/bot/find-chat')
async def find_chat(request: Request):
    """Private chats that recently messaged the alert bot, so the owner can pick theirs.

    The alert bot has no other update consumer; this reads pending updates only.
    """
    config = (await operational_settings(request.app.state.pool))['telegram']
    updates = await bot_request(config.get('bot_token'), 'getUpdates', {'limit': 50, 'timeout': 0})
    chats = {}
    for update in updates if isinstance(updates, list) else []:
        message = update.get('message') or update.get('edited_message') or {}
        chat = message.get('chat') or {}
        if chat.get('type') == 'private' and isinstance(chat.get('id'), int):
            chats[chat['id']] = {'id': str(chat['id']), 'name': ' '.join(filter(None, [chat.get('first_name'), chat.get('last_name')])),
                                 'username': chat.get('username')}
    return {'chats': list(chats.values())}


@router.post('/operational/email/test')
async def email_test(request: Request):
    from signalflex.notifications import send_email
    config = (await operational_settings(request.app.state.pool))['email']
    if not all(config.get(k) for k in ('host', 'username', 'password', 'from_address')) or not os.environ.get('OWNER_EMAIL'):
        raise HTTPException(409, 'Save SMTP host, username, password and sender first')
    try:
        await asyncio.wait_for(asyncio.to_thread(send_email,
            'SignalFlex connection test: operational alert emails can reach this inbox.', config, 'SignalFlex test alert'), 30)
    except Exception as exc:
        # SMTP errors can echo credentials or server banners; return the type only.
        raise HTTPException(502, 'Email could not be sent (' + type(exc).__name__ + '). Check host, port and app password.') from None
    return {'sent': True, 'recipient': os.environ['OWNER_EMAIL']}


@router.post('/operational/heartbeat/test')
async def heartbeat_test(request: Request):
    from signalflex.notifications import ping_monitor
    config = (await operational_settings(request.app.state.pool))['heartbeat']
    if not config.get('url'):
        raise HTTPException(409, 'Save the heartbeat URL first')
    try:
        response = await ping_monitor(config['url'])
        response.raise_for_status()
    except Exception as exc:
        raise HTTPException(502, 'Monitor ping failed (' + type(exc).__name__ + ')') from None
    return {'sent': True, 'status_code': response.status_code}
