"""Owner-only Telegram setup; codes and 2FA passwords are never persisted."""
from signalflex.rate_limits import enforce
import asyncio
import json
import time
import re
import math
import os
from contextlib import asynccontextmanager
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr
from telethon import TelegramClient, errors, functions, utils, types
from datetime import datetime, timezone
from telethon.sessions import StringSession
from signalflex.secrets import configuration, set_setting, encrypt, decrypt, cipher

from signalflex.auth import require_owner, require_account, require_account_owner

from signalflex.delivery_bot import DeliveryBotInput, delivery_bot_configuration, metadata as delivery_bot_metadata, verified_identity, verify_destination, retire_pending, route_binding

router = APIRouter()

async def require_holder(request,account_id):
    holder=await request.app.state.pool.fetchval('SELECT owner_user_id FROM accounts WHERE id=$1 AND archived_at IS NULL',account_id)
    if holder != request.state.principal['id']:
        raise HTTPException(403,'Only the account holder may authorize this session')

async def validate_source(request,account_id,peer_id, *, metadata_only=False):
    await require_account(request,account_id)
    if await request.app.state.pool.fetchval('SELECT EXISTS(SELECT 1 FROM destination_routes WHERE peer_id=$1)', int(peer_id)):
        raise HTTPException(409,'A saved destination cannot also be a source')
    if int(peer_id)>=0:
        raise HTTPException(422,'Select an accessible channel or group')
    async with account_client(request.app.state.pool,account_id) as client:
        dialogs=await client.get_dialogs()
        target=next((d for d in dialogs if d.id==int(peer_id) and isinstance(d.entity,(types.Chat,types.Channel)) and (d.is_group or d.is_channel)),None)
        if target is None:
            raise HTTPException(422,'Select an accessible channel or group')
        if getattr(target.entity,'noforwards',False) and not metadata_only:
            raise HTTPException(422,'Protected source content cannot be collected')
        return target



class ApiConfig(BaseModel):
    api_id: int = Field(gt=0)
    api_hash: SecretStr


class LoginStart(BaseModel):
    phone: str = Field(pattern=r'^\+[1-9][0-9]{6,14}$')


def code_delivery_method(value):
    # Explicit constructor names: Firebase SMS is not ordinary SMS.
    return {
        'SentCodeTypeApp':'app','SentCodeTypeSms':'sms',
        'SentCodeTypeSmsWord':'sms','SentCodeTypeSmsPhrase':'sms',
        'SentCodeTypeCall':'call','SentCodeTypeFlashCall':'flash_call',
        'SentCodeTypeMissedCall':'missed_call','SentCodeTypeEmailCode':'email',
        'CodeTypeSms':'sms','CodeTypeCall':'call',
        'CodeTypeFlashCall':'flash_call','CodeTypeMissedCall':'missed_call',
    }.get(type(value).__name__,'unknown')


def delivery_metadata(sent):
    method=code_delivery_method(getattr(sent,'type',None))
    if not getattr(sent,'phone_code_hash',None) or method=='unknown':
        raise HTTPException(409,'Telegram requested a login method not supported here; use the official Telegram app before retrying')
    next_method=code_delivery_method(getattr(sent,'next_type',None))
    raw_timeout=getattr(sent,'timeout',None)
    provider_timeout=raw_timeout if isinstance(raw_timeout,int) and not isinstance(raw_timeout,bool) and 0<=raw_timeout<=86400 else None
    return {'delivery_method':method,'next_delivery_method':next_method,
        'provider_timeout':provider_timeout,'can_resend':next_method!='unknown'}


class LoginFinish(BaseModel):
    code: SecretStr | None = None
    password: SecretStr | None = None


class Destination(BaseModel):
    account_id: int
    peer_id: str = Field(pattern=r'^-[1-9][0-9]{0,17}$')
    thread_id: int | None = Field(default=None,gt=0,strict=True)


class Activation(BaseModel):
    enabled: bool


class Onboarding:
    def __init__(self, pool):
        self.pool = pool
        self.pending = {}
        self.max_pending=max(1,min(32,int(os.getenv('TELEGRAM_MAX_PENDING_LOGINS','8'))))
        self.lock = asyncio.Lock()
        self.last_start = {}
        self.cleanup_task = asyncio.create_task(self.cleanup())

    async def cleanup(self):
        while True:
            await asyncio.sleep(30)
            async with self.lock:
                await self.expire()

    async def expire(self):
        for key, item in list(self.pending.items()):
            if time.monotonic() - item['started'] > 300:
                self.pending.pop(key)
                await asyncio.gather(item['client'].disconnect(), return_exceptions=True)

    async def close(self):
        self.cleanup_task.cancel()
        await asyncio.gather(self.cleanup_task, return_exceptions=True)
        await asyncio.gather(*(item['client'].disconnect() for item in self.pending.values()), return_exceptions=True)
        self.pending.clear()


def service(request):
    try:
        cipher()
    except (KeyError, ValueError):
        raise HTTPException(503, 'Secure session storage is not configured')
    return request.app.state.onboarding


@asynccontextmanager
async def paused_configuration(request):
    runtime = request.app.state.runtime
    async with runtime.lifecycle_lock:
        _, _, enabled = await configuration(request.app.state.pool)
        if enabled:
            raise HTTPException(409,'Pause forwarding before changing this configuration')
        await runtime.drain_paused()
        yield


@asynccontextmanager
async def live_configuration(request):
    """Change accounts or sources while forwarding keeps running.

    Holds the lifecycle lock so the supervisor cannot reconcile halfway through a
    change, then applies the committed change to the collectors immediately, so a
    removed or paused source stops being collected before the request returns.
    """
    runtime = request.app.state.runtime
    async with runtime.lifecycle_lock:
        _, _, enabled = await configuration(request.app.state.pool)
        if not enabled:
            # Forwarding is off: keep the original fully drained behaviour.
            await runtime.drain_paused()
            yield
            return
        yield
        apply = getattr(runtime,'apply_configuration',None)
        if apply:
            await apply()


@router.put('/setup/telegram-api')
async def api_config(body: ApiConfig, request: Request):
    require_owner(request)
    s = service(request)
    if not re.fullmatch(r'[0-9a-fA-F]{32}', body.api_hash.get_secret_value()):
        raise HTTPException(422, 'Invalid Telegram API hash')
    # Same lock order as disconnect/revocation: lifecycle, then login state.
    async with request.app.state.runtime.lifecycle_lock:
        async with s.lock:
            _, _, enabled = await configuration(s.pool)
            if enabled or s.pending:
                raise HTTPException(409, 'Pause forwarding and finish pending logins before replacing API credentials')
            await request.app.state.runtime.drain_paused()
            async with s.pool.acquire() as conn:
                async with conn.transaction():
                    await set_setting(conn,'telegram_api',encrypt(json.dumps({'id':body.api_id,'hash':body.api_hash.get_secret_value()})))
                    await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','telegram_api_updated')")
    return {'configured':True}


@router.post('/accounts/{account_id}/login/start')
async def login_start(account_id: int, body: LoginStart, request: Request):
    await require_holder(request,account_id)
    s = service(request)
    async with s.lock:
        await s.expire()
        if account_id in s.pending:
            raise HTTPException(409,'Login already pending; finish it or wait five minutes')
        remaining=60-(time.monotonic()-s.last_start.get(account_id,float('-inf')))
        if remaining>0:
            wait=math.ceil(remaining)
            raise HTTPException(429,f'Wait {wait} seconds before requesting another login code',headers={'Retry-After':str(wait)})
        if len(s.pending) >= s.max_pending:
            raise HTTPException(409, 'Finish an existing account login first')
        if not await s.pool.fetchval('SELECT id FROM accounts WHERE id=$1 AND archived_at IS NULL',account_id):
            raise HTTPException(404,'Account not found')
        api, _, _ = await configuration(s.pool)
        if not api:
            raise HTTPException(409,'Configure Telegram API credentials first')
        client = TelegramClient(StringSession(),api['id'],api['hash'])
        s.last_start[account_id] = time.monotonic()
        try:
            async with asyncio.timeout(30):
                await client.connect()
                sent = await client.send_code_request(body.phone)
        except asyncio.CancelledError:
            await client.disconnect()
            raise
        except errors.FloodWaitError as exc:
            await client.disconnect()
            s.last_start[account_id]=time.monotonic()+max(0,exc.seconds-60)
            raise HTTPException(429,f'Telegram requires waiting {exc.seconds} seconds',headers={'Retry-After':str(exc.seconds)})
        except (errors.PhoneNumberInvalidError,errors.PhoneNumberBannedError) as exc:
            await client.disconnect()
            detail='Telegram rejected this phone number; check the international country code' if isinstance(exc,errors.PhoneNumberInvalidError) else 'Telegram has restricted this phone number; check the account in the official Telegram app'
            raise HTTPException(400,detail) from None
        except (errors.ApiIdInvalidError,errors.ApiIdPublishedFloodError):
            await client.disconnect()
            raise HTTPException(409,'Telegram rejected the application credentials; the owner must verify API configuration') from None
        except errors.PhoneNumberFloodError:
            await client.disconnect()
            raise HTTPException(429,'Telegram limited code requests for this phone number; wait before trying again') from None
        except (TimeoutError,ConnectionError,OSError):
            await client.disconnect()
            raise HTTPException(503,'Telegram could not be reached; code delivery was not confirmed. Check existing Telegram sessions before retrying') from None
        except Exception:
            await client.disconnect()
            raise HTTPException(400,'Telegram login could not start; check account details')
        try:
            delivery=delivery_metadata(sent)
        except HTTPException:
            await client.disconnect()
            raise
        resend_after=max(60,min(86400,getattr(sent,'timeout',None) or 60))
        s.last_start[account_id]=time.monotonic()+resend_after-60
        s.pending[account_id] = {'client':client,'phone':body.phone,'hash':sent.phone_code_hash,'started':time.monotonic(),'attempts':0,'stage':'code','principal_id':request.state.principal['id'],**delivery,'resend_at':time.monotonic()+resend_after}
        return {'status':'code_required','expires_in':300,
            **delivery,'resend_after':resend_after}


@router.post('/accounts/{account_id}/login/resend')
async def login_resend(account_id:int,request:Request):
    await require_holder(request,account_id)
    s=service(request)
    async with s.lock:
        await s.expire()
        item=s.pending.get(account_id)
        if not item:raise HTTPException(409,'Login expired; start again')
        if item.get('principal_id')!=request.state.principal['id']:
            raise HTTPException(403,'Login belongs to another account holder')
        if item.get('stage')!='code' or not item.get('can_resend'):
            raise HTTPException(409,'Telegram has not offered another code delivery method for this login')
        wait=math.ceil(item.get('resend_at',0)-time.monotonic())
        if wait>0:raise HTTPException(429,f'Wait {wait} seconds before resending',headers={'Retry-After':str(wait)})
        # Consume a cooldown before the network call: an ambiguous timeout is not
        # permission to request repeated codes or create a second login session.
        item['resend_at']=time.monotonic()+60
        s.last_start[account_id]=time.monotonic()
        try:
            async with asyncio.timeout(30):
                sent=await item['client'](functions.auth.ResendCodeRequest(phone_number=item['phone'],phone_code_hash=item['hash']))
        except errors.FloodWaitError as exc:
            wait=max(1,exc.seconds)
            item['resend_at']=time.monotonic()+wait
            s.last_start[account_id]=time.monotonic()+max(0,wait-60)
            raise HTTPException(429,f'Telegram requires waiting {wait} seconds',headers={'Retry-After':str(wait)}) from None
        except errors.PhoneCodeExpiredError:
            s.pending.pop(account_id,None)
            await item['client'].disconnect()
            raise HTTPException(409,'Telegram login code expired; start again') from None
        except (TimeoutError,ConnectionError,OSError):
            item['can_resend']=False
            raise HTTPException(503,'Resend was not confirmed; check the official Telegram app before restarting login') from None
        except errors.RPCError:
            item['can_resend']=False
            raise HTTPException(400,'Telegram rejected the resend; check the official Telegram app or restart after the cooldown') from None
        try:
            delivery=delivery_metadata(sent)
        except HTTPException:
            item['can_resend']=False
            raise
        wait=max(60,min(86400,getattr(sent,'timeout',None) or 60))
        item.update(hash=sent.phone_code_hash,**delivery,resend_at=time.monotonic()+wait)
        s.last_start[account_id]=time.monotonic()+wait-60
        return {'status':'code_required','expires_in':max(0,math.floor(300-(time.monotonic()-item['started']))),
            **delivery,'resend_after':wait}


@router.get('/accounts/{account_id}/login/status')
async def login_status(account_id:int,request:Request):
    await require_holder(request,account_id)
    s=service(request)
    async with s.lock:
        await s.expire()
        item=s.pending.get(account_id)
        if not item:return {'status':'not_pending'}
        if item.get('principal_id')!=request.state.principal['id']:
            raise HTTPException(403,'Login belongs to another account holder')
        age=max(0,time.monotonic()-item['started'])
        return {'status':'pending','stage':item['stage'],'age_seconds':math.floor(age),
            'expires_in':max(0,math.floor(300-age)),
            'resend_after':max(0,math.ceil(item.get('resend_at',0)-time.monotonic())),
            'delivery_method':item.get('delivery_method','unknown'),
            'next_delivery_method':item.get('next_delivery_method','unknown'),
            'provider_timeout':item.get('provider_timeout'),
            'can_resend':item.get('can_resend',False) and item['stage']=='code'}


@router.post('/accounts/{account_id}/login/finish')
async def login_finish(account_id: int, body: LoginFinish, request: Request):
    await require_holder(request,account_id)
    s = service(request)
    async with s.lock:
        await s.expire()
        item = s.pending.get(account_id)
        if not item:
            raise HTTPException(409,'Login expired; start again')
        if item.get('principal_id') != request.state.principal['id']:
            raise HTTPException(403,'Login belongs to another account holder')
        if bool(body.password) == bool(body.code):
            raise HTTPException(422, 'Provide exactly one login code or 2FA password')
        if (item.get('stage', 'code') == 'password') != bool(body.password):
            raise HTTPException(409, 'Complete the current Telegram login step')
        item['attempts'] += 1
        if item['attempts'] > 5:
            s.pending.pop(account_id)
            await item['client'].disconnect()
            raise HTTPException(429,'Too many attempts; restart login')
        client = item['client']
        try:
            if body.password:
                await client.sign_in(password=body.password.get_secret_value())
            elif body.code:
                await client.sign_in(phone=item['phone'],code=body.code.get_secret_value(),phone_code_hash=item['hash'])
            else:
                raise HTTPException(422,'Code or 2FA password is required')
            me = await client.get_me()
            if me is None or getattr(me,'bot',False):
                raise HTTPException(400, 'An authorized personal Telegram account is required')
            async with s.pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute('''INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id)
                        VALUES($1,$2,$3) ON CONFLICT(account_id) DO UPDATE SET encrypted_session=EXCLUDED.encrypted_session,
                        telegram_user_id=EXCLUDED.telegram_user_id,updated_at=now()''',account_id,encrypt(client.session.save()),me.id)
                    await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",f'account_authorized:{account_id}')
        except asyncio.CancelledError:
            s.pending.pop(account_id, None)
            await client.disconnect()
            raise
        except errors.SessionPasswordNeededError:
            item['stage'] = 'password'
            return {'status':'password_required'}
        except errors.PhoneCodeExpiredError:
            s.pending.pop(account_id)
            await client.disconnect()
            raise HTTPException(409, 'Telegram login code expired; start again')
        except errors.FloodWaitError as exc:
            raise HTTPException(429,f'Telegram requires waiting {exc.seconds} seconds')
        except errors.RPCError:
            raise HTTPException(400,'Telegram rejected the login; verify the code or password')
        except Exception as exc:
            if isinstance(exc,HTTPException):
                raise
            s.pending.pop(account_id, None)
            await client.disconnect()
            raise HTTPException(409,'Session could not be saved; check whether this Telegram account is already connected')
        s.pending.pop(account_id)
        await client.disconnect()
        return {'status':'authorized'}


@router.post('/accounts/{account_id}/login/cancel')
async def login_cancel(account_id: int, request: Request):
    await require_account_owner(request,account_id)
    s = service(request)
    async with s.lock:
        item = s.pending.pop(account_id, None)
        if item:
            await item['client'].disconnect()
    return {'status':'cancelled'}


@asynccontextmanager
async def account_client(pool, account_id):
    api, _, _ = await configuration(pool)
    session = await pool.fetchval('SELECT encrypted_session FROM account_sessions WHERE account_id=$1',account_id)
    if not api or not session:
        raise HTTPException(409,'Authorize this account first')
    client = TelegramClient(StringSession(decrypt(session)),api['id'],api['hash'])
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise HTTPException(409,'Telegram session has expired')
        yield client
    finally:
        await client.disconnect()


def folder_memberships(dialog,filters):
    result=[]
    for folder in filters:
        if not hasattr(folder,'id'):
            continue
        included={utils.get_peer_id(p) for p in getattr(folder,'include_peers',[])+getattr(folder,'pinned_peers',[])}
        excluded={utils.get_peer_id(p) for p in getattr(folder,'exclude_peers',[])}
        member=dialog.id in included
        if not member:
            member=bool((dialog.is_group and getattr(folder,'groups',False)) or
                (dialog.is_channel and not dialog.is_group and getattr(folder,'broadcasts',False)))
            raw=getattr(dialog,'dialog',None)
            mute=getattr(getattr(raw,'notify_settings',None),'mute_until',None)
            muted=bool(mute and mute>datetime.now(timezone.utc))
            if (getattr(folder,'exclude_read',False) and not getattr(dialog,'unread_count',0) and not getattr(raw,'unread_mark',False)) or (getattr(folder,'exclude_archived',False) and getattr(dialog,'archived',False)) or (getattr(folder,'exclude_muted',False) and muted):
                member=False
        if member and dialog.id not in excluded:
            title=getattr(folder,'title','')
            result.append({'id':folder.id,'title':getattr(title,'text',title)})
    return result

@router.get('/accounts/{account_id}/dialogs')
async def dialogs(account_id: int, request: Request):
    await require_account(request,account_id)
    enforce(request.state.principal["email"], "dialogs", 20)
    s = service(request)
    async with account_client(s.pool,account_id) as client:
        response=await client(functions.messages.GetDialogFiltersRequest())
        filters=getattr(response,'filters',response)
        return [{'peer_id':str(d.id),'title':d.name,'restricted':bool(getattr(d.entity,'noforwards',False)),
            'is_forum':bool(getattr(d.entity,'forum',False)),'is_channel':bool(d.is_channel),'is_group':bool(d.is_group),
            'is_private':not bool(getattr(d.entity,'username',None) or any(getattr(u,'active',False) for u in (getattr(d.entity,'usernames',None) or []))),
            'folders':folder_memberships(d,filters)}
            for d in await client.get_dialogs() if d.id<0 and isinstance(d.entity,(types.Chat,types.Channel)) and (d.is_group or d.is_channel)]


def topic_request(name, peer, **kwargs):
    # Telethon moved these requests from channels to messages in newer layers.
    module=functions.messages if hasattr(functions.messages,name) else functions.channels
    request=getattr(module,name)
    key='peer' if module is functions.messages else 'channel'
    return request(**{key:peer},**kwargs)

async def private_forum(client,peer_id):
    target=next((d for d in await client.get_dialogs() if d.id==peer_id and d.id<0 and
        isinstance(d.entity,types.Channel) and d.is_group),None)
    if not target or not getattr(target.entity,'forum',False) or getattr(target.entity,'username',None) or any(getattr(u,'active',False) for u in (getattr(target.entity,'usernames',None) or [])):
        raise HTTPException(422,'Select an accessible private forum group')
    return target

@router.get('/accounts/{account_id}/topics')
async def topics(account_id:int,peer_id:int,request:Request):
    await require_account(request,account_id)
    enforce(request.state.principal['email'],'topics',20)
    if peer_id>=0:raise HTTPException(422,'Select a private forum group')
    async with account_client(service(request).pool,account_id) as client:
        target=await private_forum(client,peer_id)
        result=await client(topic_request('GetForumTopicsRequest',target.entity,offset_date=None,offset_id=0,offset_topic=0,limit=100))
        return [{'id':t.id,'title':t.title,'closed':bool(getattr(t,'closed',False))}
            for t in result.topics if isinstance(t,types.ForumTopic)]


@router.put('/setup/destination')
async def destination(body: Destination, request: Request):
    require_owner(request)
    async with paused_configuration(request):
        s = service(request)
        _, _, enabled = await configuration(s.pool)
        if enabled:
            raise HTTPException(409, 'Pause forwarding before changing its destination')
        if await s.pool.fetchval('SELECT EXISTS(SELECT 1 FROM destination_routes WHERE peer_id=$1)', int(body.peer_id)):
            raise HTTPException(409, 'An extra destination cannot also be Main')
        topic_closed=False
        async with account_client(s.pool,body.account_id) as client:
            ds = await client.get_dialogs()
            target = next((d for d in ds if d.id == int(body.peer_id) and d.id<0 and isinstance(d.entity,(types.Chat,types.Channel)) and d.is_group),None)
            if not target or getattr(target.entity,'username',None) or any(getattr(u,'active',False) for u in (getattr(target.entity,'usernames',None) or [])):
                raise HTTPException(422,'Select a private group that this account has joined')
            forum=bool(getattr(target.entity,'forum',False))
            if forum and body.thread_id is None:raise HTTPException(422,'Select a destination topic for this forum group')
            if not forum and body.thread_id is not None:raise HTTPException(422,'This group does not support topics')
            if body.thread_id is not None:
                result=await client(topic_request('GetForumTopicsByIDRequest',target.entity,topics=[body.thread_id]))
                topic=next((t for t in result.topics if isinstance(t,types.ForumTopic) and t.id==body.thread_id),None)
                if topic is None:raise HTTPException(422,'Selected topic is unavailable in this group')
                topic_closed=bool(getattr(topic,'closed',False))
        if await s.pool.fetchval('SELECT id FROM sources WHERE telegram_peer_id=$1 AND archived_at IS NULL',int(body.peer_id)):
            raise HTTPException(409,'Destination cannot also be a source')
        bot=await delivery_bot_configuration(s.pool)
        await verify_destination(bot,int(body.peer_id),body.thread_id,closed=topic_closed)
        async with s.pool.acquire() as conn:
            async with conn.transaction():
                previous=await conn.fetchval("SELECT value FROM app_settings WHERE key='destination'")
                previous_thread=await conn.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
                if previous!=body.peer_id or previous_thread!=(str(body.thread_id) if body.thread_id is not None else None):
                    await retire_pending(conn)
                await set_setting(conn,'destination',body.peer_id)
                await set_setting(conn,'destination_display',json.dumps({
                    'peer':body.peer_id,'title':getattr(target.entity,'title',None)}))
                if body.thread_id is not None:await set_setting(conn,'destination_thread_id',str(body.thread_id))
                else:await conn.execute("DELETE FROM app_settings WHERE key='destination_thread_id'")
                await conn.execute("DELETE FROM app_settings WHERE key='delivery_account'")
                await set_setting(conn,'delivery_bot_destination_verified',json.dumps(route_binding(bot['id'],int(body.peer_id),body.thread_id)))
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','destination_updated')")
        return {'configured':True}


@router.put('/setup/activation')
async def activation(body: Activation, request: Request):
    require_owner(request)
    async with request.app.state.runtime.lifecycle_lock:
        s = service(request)
        api, destination, _ = await configuration(s.pool)
        if body.enabled and (not api or not destination):
            raise HTTPException(409,'Configure API credentials and destination before enabling forwarding')
        if body.enabled:
            bot=await delivery_bot_configuration(s.pool)
            verified=await s.pool.fetchval("SELECT value FROM app_settings WHERE key='delivery_bot_destination_verified'")
            raw_thread=await s.pool.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
            thread_id=int(raw_thread) if raw_thread else None
            if not bot or not verified or json.loads(verified)!=route_binding(bot['id'],destination,thread_id):
                raise HTTPException(409,'Configure a delivery bot and verify its private destination first')
            if await s.pool.fetchval('SELECT EXISTS(SELECT 1 FROM destination_routes WHERE peer_id=$1)', destination):
                raise HTTPException(409, 'An extra destination cannot also be Main')
            await verify_destination(bot,destination,thread_id)
            count = await s.pool.fetchval('''SELECT count(*) FROM accounts a
                JOIN account_sessions se ON se.account_id=a.id
                JOIN account_sources x ON x.account_id=a.id JOIN sources s ON s.id=x.source_id
                WHERE a.enabled AND s.enabled''')
            if not count:
                raise HTTPException(409, 'Enable an authorized account and at least one mapped source first')
            if await s.pool.fetchval('SELECT id FROM sources WHERE telegram_peer_id=$1 AND archived_at IS NULL',destination):
                raise HTTPException(409, 'Destination cannot also be a source')
        async with s.pool.acquire() as conn:
            async with conn.transaction():
                if body.enabled:
                    from signalflex.fresh_start import activate_cutoff
                    await activate_cutoff(conn,request.state.principal['email'])
                await set_setting(conn,'enabled','true' if body.enabled else 'false')
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",f'forwarding_enabled:{body.enabled}')
        if not body.enabled:
            await request.app.state.runtime.drain_paused()
        return {'enabled':body.enabled}


@router.post('/accounts/{account_id}/disconnect')
async def disconnect_account(account_id:int,request:Request):
    await require_account_owner(request,account_id)
    s=service(request)
    async with paused_configuration(request):
        async with s.lock:
            s.last_start.pop(account_id,None)
            item=s.pending.pop(account_id,None)
            if item:
                await item['client'].disconnect()
            async with s.pool.acquire() as conn:
                async with conn.transaction():
                    row=await conn.fetchrow('UPDATE accounts SET enabled=false WHERE id=$1 AND archived_at IS NULL RETURNING id',account_id)
                    if row is None:
                        raise HTTPException(404,'Account not found')
                    await conn.execute('DELETE FROM account_sessions WHERE account_id=$1',account_id)
                    await conn.execute("DELETE FROM app_settings WHERE key IN ('destination','destination_thread_id','delivery_account') AND EXISTS(SELECT 1 FROM app_settings WHERE key='delivery_account' AND value=$1)",str(account_id))
                    await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",f'account_disconnected:{account_id}')
    return {'disconnected':True}


@router.delete('/setup/destination')
async def clear_destination(request:Request):
    require_owner(request)
    async with paused_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                await retire_pending(conn)
                await conn.execute("DELETE FROM app_settings WHERE key IN ('destination','destination_thread_id','delivery_account','delivery_bot_destination_verified')")
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','destination_cleared')")
    return {'configured':False}


@router.get('/setup/delivery-bot')
async def get_delivery_bot(request:Request):
    require_owner(request)
    return delivery_bot_metadata(await delivery_bot_configuration(service(request).pool))

@router.put('/setup/delivery-bot')
async def configure_delivery_bot(body:DeliveryBotInput,request:Request):
    require_owner(request)
    async with paused_configuration(request):
        s=service(request)
        async with s.lock:
            config=await verified_identity(body.token.get_secret_value())
            async with s.pool.acquire() as conn:
                async with conn.transaction():
                    await retire_pending(conn)
                    await set_setting(conn,'delivery_bot',encrypt(json.dumps(config)))
                    await conn.execute("DELETE FROM app_settings WHERE key IN ('destination','destination_thread_id','delivery_account','delivery_bot_destination_verified')")
                    await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','delivery_bot_configured')")
            return delivery_bot_metadata(config)

@router.delete('/setup/delivery-bot')
async def remove_delivery_bot(request:Request):
    require_owner(request)
    async with paused_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                await retire_pending(conn)
                await conn.execute("DELETE FROM app_settings WHERE key IN ('delivery_bot','destination','destination_thread_id','delivery_account','delivery_bot_destination_verified')")
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','delivery_bot_removed')")
    return {'configured':False}


class FreshStartInput(BaseModel):
    confirm: bool

@router.get('/setup/fresh-start')
async def fresh_start_status(request:Request):
    require_owner(request)
    pool=request.app.state.pool
    return {'prepared':await pool.fetchval("SELECT value FROM app_settings WHERE key='fresh_start_pending'")=='true',
        'source_count':await pool.fetchval('SELECT count(*) FROM sources WHERE start_after_message_id IS NOT NULL AND enabled')}

@router.post('/setup/fresh-start')
async def fresh_start(body:FreshStartInput,request:Request):
    require_owner(request)
    if body.confirm is not True:raise HTTPException(422,'Explicit fresh-start confirmation required')
    from signalflex.fresh_start import prepare
    async with paused_configuration(request):
        return await prepare(request)
