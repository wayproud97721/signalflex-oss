import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from contextlib import asynccontextmanager
import pytest
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from telethon import errors
from signalflex import onboarding as ob
from signalflex.secrets import encrypt,decrypt


@pytest.fixture
def environment(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    monkeypatch.setattr(ob,'configuration',AsyncMock(return_value=({'id':123,'hash':'a'*32},-1001,False)))


def client():
    return SimpleNamespace(connect=AsyncMock(),disconnect=AsyncMock(),
        send_code_request=AsyncMock(return_value=SimpleNamespace(phone_code_hash='temporary-hash',type=ob.types.auth.SentCodeTypeApp(length=5),next_type=None,timeout=60)),
        sign_in=AsyncMock(),get_me=AsyncMock(return_value=SimpleNamespace(id=42,bot=False)),
        session=SimpleNamespace(save=lambda:'sensitive-session'))


def setup(monkeypatch):
    pool = SimpleNamespace(fetchval=AsyncMock(return_value=1),execute=AsyncMock())
    @asynccontextmanager
    async def acquired():
        yield pool
    @asynccontextmanager
    async def transaction():
        yield
    pool.acquire=acquired
    pool.transaction=transaction
    service = ob.Onboarding(pool)
    request = SimpleNamespace(state=SimpleNamespace(principal={'id':1,'role':'owner'}),app=SimpleNamespace(state=SimpleNamespace(onboarding=service,pool=pool,runtime=SimpleNamespace(lifecycle_lock=asyncio.Lock(),drain_paused=AsyncMock()))))
    telegram = client()
    monkeypatch.setattr(ob,'TelegramClient',lambda *args:telegram)
    return service,request,telegram


def test_otp_and_2fa_persist_only_encrypted_session(environment,monkeypatch):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        try:
            assert (await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request))['status']=='code_required'
            telegram.sign_in.side_effect=[errors.SessionPasswordNeededError(None),None]
            assert (await ob.login_finish(1,ob.LoginFinish(code='12345'),request))['status']=='password_required'
            service.pool.execute.assert_not_awaited()
            assert (await ob.login_finish(1,ob.LoginFinish(password='secret-2fa'),request))['status']=='authorized'
            args=[c.args for c in service.pool.execute.await_args_list if "INSERT INTO account_sessions" in c.args[0]][-1]
            assert args[1]==1 and decrypt(args[2])=='sensitive-session' and args[3]==42
            assert 'secret-2fa' not in str(args) and '12345' not in str(args)
            audits=[c.args for c in service.pool.execute.await_args_list if 'audit_events' in c.args[0]]
            assert audits[-1][1] == 'account_authorized:1'
            assert all(secret not in str(audits) for secret in ['+880123456789','secret-2fa','12345','sensitive-session'])
            assert not service.pending
            telegram.disconnect.assert_awaited_once()
        finally:
            await service.close()
    asyncio.run(scenario())


def test_expired_login_disconnects_and_cannot_finish(environment,monkeypatch):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        try:
            await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            service.pending[1]['started']=time.monotonic()-301
            with pytest.raises(HTTPException) as exc:
                await ob.login_finish(1,ob.LoginFinish(code='12345'),request)
            assert exc.value.status_code==409 and not service.pending
            telegram.disconnect.assert_awaited_once()
            telegram.sign_in.assert_not_awaited()
        finally:
            await service.close()
    asyncio.run(scenario())


def test_cancel_removes_pending_login_and_throttles_restart(environment,monkeypatch):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        try:
            body=ob.LoginStart(phone='+880123456789')
            await ob.login_start(1,body,request)
            await ob.login_cancel(1,request)
            assert not service.pending
            with pytest.raises(HTTPException) as exc:
                await ob.login_start(1,body,request)
            assert exc.value.status_code==429
            assert telegram.send_code_request.await_count==1
        finally:
            await service.close()
    asyncio.run(scenario())


def test_password_cannot_skip_code_phase(environment,monkeypatch):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        try:
            await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            with pytest.raises(HTTPException) as exc:
                await ob.login_finish(1,ob.LoginFinish(password='secret'),request)
            assert exc.value.status_code==409
            telegram.sign_in.assert_not_awaited()
        finally:
            await service.close()
    asyncio.run(scenario())


def test_session_cipher_authenticates_contents(environment,monkeypatch):
    ciphertext=encrypt('session-value')
    assert ciphertext!='session-value' and decrypt(ciphertext)=='session-value'
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    with pytest.raises(InvalidToken):
        decrypt(ciphertext)


def test_activation_requires_selected_authorized_sources(environment,monkeypatch):
    async def scenario():
        service,request,_=setup(monkeypatch)
        service.pool.fetchval.return_value=0
        try:
            with pytest.raises(HTTPException) as exc:
                await ob.activation(ob.Activation(enabled=True),request)
            assert exc.value.status_code==409
            service.pool.execute.assert_not_awaited()
        finally:
            await service.close()
    asyncio.run(scenario())


def test_duplicate_telegram_identity_does_not_leave_authorized_client_open(environment,monkeypatch):
    import asyncpg
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        try:
            await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            service.pool.execute.side_effect=asyncpg.UniqueViolationError('duplicate Telegram identity')
            with pytest.raises(HTTPException) as exc:
                await ob.login_finish(1,ob.LoginFinish(code='12345'),request)
            assert exc.value.status_code==409
            assert not service.pending
            telegram.disconnect.assert_awaited_once()
        finally:
            await service.close()
    asyncio.run(scenario())


def test_reauthorization_replaces_encrypted_session_and_bumps_version(environment,monkeypatch):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        try:
            await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            await ob.login_finish(1,ob.LoginFinish(code='12345'),request)
            first=[c.args for c in service.pool.execute.await_args_list if "INSERT INTO account_sessions" in c.args[0]][-1][2]
            service.last_start[1]=time.monotonic()-61
            telegram.session.save=lambda:'replacement-session'
            await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            await ob.login_finish(1,ob.LoginFinish(code='67890'),request)
            statement,_,second,_=[c.args for c in service.pool.execute.await_args_list if "INSERT INTO account_sessions" in c.args[0]][-1]
            assert 'ON CONFLICT(account_id) DO UPDATE' in statement and 'updated_at=now()' in statement
            assert first!=second and decrypt(second)=='replacement-session'
        finally:
            await service.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('public,restricted,expected',[(False,False,200),(True,False,422),(False,True,422)])
def test_destination_checks_private_group_and_image_permission(environment,monkeypatch,public,restricted,expected):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        entity=ob.types.Channel(id=1,title='Group',photo=ob.types.ChatPhotoEmpty(),date=None,megagroup=True,username='public_alias' if public else None,default_banned_rights=ob.types.ChatBannedRights(until_date=None,send_photos=restricted))
        telegram.get_dialogs=AsyncMock(return_value=[SimpleNamespace(id=-1001,is_group=True,entity=entity)])
        telegram.get_permissions=AsyncMock(return_value=SimpleNamespace(is_admin=False,is_banned=False,has_left=False))
        @asynccontextmanager
        async def connected(*args):
            yield telegram
        @asynccontextmanager
        async def acquired():
            yield connection
        @asynccontextmanager
        async def transaction():
            yield
        connection=SimpleNamespace(transaction=transaction,execute=AsyncMock())
        service.pool.acquire=acquired
        service.pool.fetchval.return_value=None
        monkeypatch.setattr(ob,'account_client',connected)
        monkeypatch.setattr(ob,'delivery_bot_configuration',AsyncMock(return_value={'id':42,'token':'test'}))
        monkeypatch.setattr(ob,'verify_destination',AsyncMock(side_effect=HTTPException(422,'Bot cannot send media') if restricted else None))
        connection.fetchval=AsyncMock(return_value='-1001')
        try:
            if expected==200:
                await ob.destination(ob.Destination(account_id=1,peer_id='-1001'),request)
                assert [c.args[1:] for c in connection.execute.await_args_list if "INSERT INTO app_settings" in c.args[0]]==[('destination','-1001'),('destination_display','{"peer": "-1001", "title": "Group"}'),('delivery_bot_destination_verified','{"bot_id": 42, "peer_id": -1001}')]
            else:
                with pytest.raises(HTTPException) as exc:
                    await ob.destination(ob.Destination(account_id=1,peer_id='-1001'),request)
                assert exc.value.status_code==expected
                connection.execute.assert_not_awaited()
        finally:
            await service.close()
    asyncio.run(scenario())


def test_folder_membership_respects_explicit_and_dynamic_exclusions():
    from telethon.tl.types import InputPeerChannel
    d=SimpleNamespace(id=-1000000000001,is_group=False,is_channel=True,unread_count=0,archived=False)
    explicit=SimpleNamespace(id=2,title='Trading',include_peers=[InputPeerChannel(1,0)],pinned_peers=[],exclude_peers=[],exclude_read=True)
    dynamic=SimpleNamespace(id=3,title='Unread channels',include_peers=[],pinned_peers=[],exclude_peers=[],broadcasts=True,exclude_read=True)
    assert ob.folder_memberships(d,[explicit,dynamic])==[{'id':2,'title':'Trading'}]
    explicit.exclude_peers=[InputPeerChannel(1,0)]
    assert ob.folder_memberships(d,[explicit])==[]

def test_holder_only_login_and_pending_principal_binding(environment,monkeypatch):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        try:
            request.state.principal={'id':2,'role':'owner'}
            with pytest.raises(HTTPException) as exc:
                await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            assert exc.value.status_code==403
            telegram.send_code_request.assert_not_awaited()
            request.state.principal={'id':1,'role':'member'}
            await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            service.pending[1]['principal_id']=99
            with pytest.raises(HTTPException) as exc:
                await ob.login_finish(1,ob.LoginFinish(code='12345'),request)
            assert exc.value.status_code==403
            telegram.sign_in.assert_not_awaited()
        finally:
            await service.close()
    asyncio.run(scenario())

def test_api_replacement_serializes_login_and_activation(environment,monkeypatch):
    async def scenario():
        service,request,telegram=setup(monkeypatch)
        entered=asyncio.Event();release=asyncio.Event()
        current={'id':123,'hash':'a'*32}
        factory_calls=[]
        async def config(pool):
            return dict(current),-1001,False
        def factory(session,api_id,api_hash):
            factory_calls.append((api_id,api_hash))
            return telegram
        async def blocked_save(conn,key,value):
            entered.set()
            await release.wait()
            import json
            current.update(json.loads(decrypt(value)))
        monkeypatch.setattr(ob,'configuration',config)
        monkeypatch.setattr(ob,'TelegramClient',factory)
        monkeypatch.setattr(ob,'set_setting',blocked_save)
        tasks=[]
        try:
            save=asyncio.create_task(ob.api_config(ob.ApiConfig(api_id=456,api_hash='b'*32),request))
            tasks.append(save)
            await asyncio.wait_for(entered.wait(),1)
            login=asyncio.create_task(ob.login_start(1,ob.LoginStart(phone='+880123456789'),request))
            tasks.append(login)
            await asyncio.sleep(0)
            assert not login.done()
            telegram.send_code_request.assert_not_awaited()
            assert factory_calls==[]
            release.set()
            assert await save=={'configured':True}
            assert (await login)['status']=='code_required'
            assert factory_calls==[(456,'b'*32)]
            telegram.send_code_request.assert_awaited_once_with('+880123456789')
            request.app.state.runtime.drain_paused.assert_awaited_once()
            with pytest.raises(HTTPException) as exc:
                await ob.api_config(ob.ApiConfig(api_id=789,api_hash='c'*32),request)
            assert exc.value.status_code==409
        finally:
            release.set()
            await asyncio.gather(*tasks,return_exceptions=True)
            await service.close()
    asyncio.run(scenario())

def test_multiple_login_clients_and_delivery_channels_are_isolated(environment,monkeypatch):
    async def scenario():
        s,request,_=setup(monkeypatch)
        first,second=client(),client()
        first.send_code_request.return_value=SimpleNamespace(phone_code_hash='one',type=ob.types.auth.SentCodeTypeApp(length=5),timeout=90,next_type=None)
        second.send_code_request.return_value=SimpleNamespace(phone_code_hash='two',type=ob.types.auth.SentCodeTypeSms(length=5),timeout=60,next_type=None)
        clients=iter([first,second])
        monkeypatch.setattr(ob,'TelegramClient',lambda *args:next(clients))
        try:
            one=await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            two=await ob.login_start(2,ob.LoginStart(phone='+880123456780'),request)
            assert one['delivery_method']=='app' and one['resend_after']==90
            assert s.last_start[1]-time.monotonic()>25
            assert two['delivery_method']=='sms'
            assert s.pending[1]['client'] is first and s.pending[2]['client'] is second
            assert s.pending[1]['hash']!=s.pending[2]['hash']
            assert 'phone' not in one and 'hash' not in str(one)
        finally:await s.close()
    asyncio.run(scenario())

@pytest.mark.parametrize('error,status,phrase',[
    (errors.PhoneNumberInvalidError(request=None),400,'country code'),
    (errors.ApiIdInvalidError(request=None),409,'application credentials'),
    (errors.PhoneNumberFloodError(request=None),429,'limited code requests'),
    (ConnectionError('secret provider detail'),503,'could not be reached'),
])
def test_login_start_errors_are_actionable_and_redacted(environment,monkeypatch,error,status,phrase):
    async def scenario():
        s,request,telegram=setup(monkeypatch)
        telegram.send_code_request.side_effect=error
        try:
            with pytest.raises(HTTPException) as caught:
                await ob.login_start(2,ob.LoginStart(phone='+880123456789'),request)
            assert caught.value.status_code==status and phrase in caught.value.detail
            assert 'secret provider detail' not in caught.value.detail and '+880' not in caught.value.detail
            assert not s.pending
            telegram.disconnect.assert_awaited_once()
        finally:await s.close()
    asyncio.run(scenario())


def test_resend_uses_same_pending_session_and_replaces_hash(environment,monkeypatch):
    async def run():
        service,request,_=setup(monkeypatch)
        telegram=AsyncMock(return_value=SimpleNamespace(phone_code_hash='new-hash',type=type('SentCodeTypeSms',(),{})(),next_type=None,timeout=90))
        started=time.monotonic()-30
        service.pending[1]={'client':telegram,'phone':'+880123456789','hash':'old-hash','started':started,'attempts':2,'stage':'code','principal_id':1,'can_resend':True,'resend_at':0}
        try:
            result=await ob.login_resend(1,request)
            sent=telegram.await_args.args[0]
            assert sent.phone_number=='+880123456789' and sent.phone_code_hash=='old-hash'
            assert service.pending[1]['hash']=='new-hash' and service.pending[1]['started']==started
            assert service.pending[1]['attempts']==2 and result['delivery_method']=='sms'
            assert result['can_resend'] is False and result['resend_after']==90
            assert 'hash' not in str(result) and '+880' not in str(result)
        finally:await service.close()
    asyncio.run(run())

@pytest.mark.parametrize('changes,status',[
    ({'principal_id':2},403),({'can_resend':False},409),({'stage':'password'},409),
    ({'resend_at':float('inf')},429),
])
def test_resend_denies_wrong_holder_stage_or_cooldown(environment,monkeypatch,changes,status):
    async def run():
        service,request,_=setup(monkeypatch)
        telegram=AsyncMock()
        item={'client':telegram,'phone':'+880123456789','hash':'old','started':time.monotonic(),'stage':'code','principal_id':1,'can_resend':True,'resend_at':0}
        # Use a finite future time; cooldown values are generated by the server.
        item.update({k:(time.monotonic()+90 if v==float('inf') else v) for k,v in changes.items()})
        service.pending[1]=item
        try:
            with pytest.raises(HTTPException) as exc:await ob.login_resend(1,request)
            assert exc.value.status_code==status
            telegram.assert_not_awaited()
        finally:await service.close()
    asyncio.run(run())

def test_resend_floodwait_preserves_other_account(environment,monkeypatch):
    async def run():
        service,request,_=setup(monkeypatch)
        telegram=AsyncMock(side_effect=errors.FloodWaitError(None,capture=120))
        item={'client':telegram,'phone':'+880123456789','hash':'old','started':time.monotonic(),'stage':'code','principal_id':1,'can_resend':True,'resend_at':0}
        service.pending[1]=item
        other=client();service.pending[2]={'client':other,'started':time.monotonic()}
        try:
            with pytest.raises(HTTPException) as exc:await ob.login_resend(1,request)
            assert exc.value.status_code==429 and exc.value.headers['Retry-After']=='120'
            assert item['hash']=='old' and item['resend_at']>time.monotonic()+110
            other.disconnect.assert_not_awaited()
            service.pool.execute.assert_not_awaited()
        finally:await service.close()
    asyncio.run(run())

def test_pending_login_concurrency_config(environment,monkeypatch):
    async def run():
        monkeypatch.setenv('TELEGRAM_MAX_PENDING_LOGINS','5')
        service,_,_=setup(monkeypatch)
        try:assert service.max_pending==5
        finally:await service.close()
    asyncio.run(run())

@pytest.mark.parametrize('name,expected',[
    ('SentCodeTypeFirebaseSms','unknown'),('SentCodeTypeFragmentSms','unknown'),
    ('SentCodeTypeSetUpEmailRequired','unknown'),('SentCodeTypeFlashCall','flash_call'),
    ('SentCodeTypeMissedCall','missed_call'),('SentCodeTypeEmailCode','email'),
])
def test_delivery_constructor_mapping_is_explicit(name,expected):
    assert ob.code_delivery_method(type(name,(),{})())==expected

@pytest.mark.parametrize('name',['SentCodeTypeFirebaseSms','SentCodeTypeFragmentSms','SentCodeTypeSetUpEmailRequired'])
def test_unsupported_delivery_never_enters_code_stage(environment,monkeypatch,name):
    async def run():
        s,request,telegram=setup(monkeypatch)
        telegram.send_code_request.return_value=SimpleNamespace(phone_code_hash='private-hash',type=type(name,(),{})())
        try:
            with pytest.raises(HTTPException) as exc:
                await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            assert exc.value.status_code==409 and 'private-hash' not in exc.value.detail
            assert not s.pending
            telegram.disconnect.assert_awaited_once()
        finally:await s.close()
    asyncio.run(run())

def test_pending_status_redacted_scoped_and_expires(environment,monkeypatch):
    async def run():
        s,request,telegram=setup(monkeypatch)
        try:
            await ob.login_start(1,ob.LoginStart(phone='+880123456789'),request)
            result=await ob.login_status(1,request)
            assert set(result)=={'status','stage','age_seconds','expires_in','resend_after','delivery_method','next_delivery_method','provider_timeout','can_resend'}
            assert result['delivery_method']=='app' and result['provider_timeout']==60
            assert result['can_resend'] is False and 0<result['expires_in']<=300
            assert all(secret not in str(result) for secret in ['temporary-hash','+880','sensitive-session'])
            s.pending[1]['principal_id']=2
            with pytest.raises(HTTPException) as exc:await ob.login_status(1,request)
            assert exc.value.status_code==403
            s.pending[1]['principal_id']=1
            s.pending[1]['started']-=301
            assert await ob.login_status(1,request)=={'status':'not_pending'}
            telegram.disconnect.assert_awaited_once()
            telegram.send_code_request.assert_awaited_once()
        finally:await s.close()
    asyncio.run(run())

def test_pending_status_denies_nonholder_before_service_access(environment,monkeypatch):
    async def run():
        s,request,telegram=setup(monkeypatch)
        s.pool.fetchval.return_value=2
        try:
            with pytest.raises(HTTPException) as exc:await ob.login_status(1,request)
            assert exc.value.status_code==403
            telegram.connect.assert_not_awaited()
            telegram.send_code_request.assert_not_awaited()
        finally:await s.close()
    asyncio.run(run())
