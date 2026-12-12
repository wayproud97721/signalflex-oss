import asyncio
import os
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncpg
import pytest
from cryptography.fernet import Fernet
from signalflex import onboarding,management
from signalflex.runtime import Runtime

@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')
def test_archive_waits_for_inflight_login_then_purges_session_and_runtime(monkeypatch):
    async def scenario():
        monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
        monkeypatch.setattr(onboarding,'configuration',AsyncMock(return_value=(None,None,False)))
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        service=onboarding.Onboarding(pool)
        runtime=Runtime(pool)
        runtime.closing=True
        owner=await pool.fetchval("SELECT id FROM team_users WHERE role='owner'")
        suffix=uuid.uuid4().hex[:10]
        aid=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref,owner_user_id) VALUES($1,'legacy-ref',$2) RETURNING id",'archive_race_'+suffix,owner)
        sid=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES($1,'Archived history source') RETURNING id",-int(suffix,16))
        await pool.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2)',aid,sid)
        await pool.execute('INSERT INTO account_assignments(user_id,account_id) VALUES($1,$2)',owner,aid)
        mid=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_by_account_id) VALUES($1,1,now(),$2) RETURNING id",sid,aid)
        entered=asyncio.Event();release=asyncio.Event();collector_closed=asyncio.Event()
        async def sign_in(**kwargs):
            entered.set()
            await release.wait()
        client=SimpleNamespace(sign_in=sign_in,get_me=AsyncMock(return_value=SimpleNamespace(id=int(suffix,16),bot=False)),
            session=SimpleNamespace(save=lambda:'authorized-session-not-for-output'),disconnect=AsyncMock())
        service.pending[aid]={'client':client,'phone':'+880123456789','hash':'temporary','started':time.monotonic(),'attempts':0,'stage':'code','principal_id':owner}
        service.last_start[aid]=time.monotonic()
        async def collector():
            try: await asyncio.Event().wait()
            finally: collector_closed.set()
        runtime.tasks['active']=(None,asyncio.create_task(collector()))
        runtime.clients['active']=client
        runtime.delivery_enabled=True
        request=SimpleNamespace(state=SimpleNamespace(principal={'id':owner,'role':'owner','email':'owner@gmail.com'}),app=SimpleNamespace(state=SimpleNamespace(pool=pool,onboarding=service,runtime=runtime)))
        finish=asyncio.create_task(onboarding.login_finish(aid,onboarding.LoginFinish(code='12345'),request))
        await entered.wait()
        archive=asyncio.create_task(management.archive_account(aid,request))
        await asyncio.wait_for(collector_closed.wait(),1)
        assert not archive.done()
        release.set()
        try:
            assert (await finish)['status']=='authorized'
            assert (await archive)['archived']
            assert not runtime.clients and not runtime.tasks and not runtime.delivery_enabled
            assert aid not in service.pending and aid not in service.last_start
            assert await pool.fetchval('SELECT count(*) FROM account_sessions WHERE account_id=$1',aid)==0
            assert await pool.fetchval('SELECT count(*) FROM account_assignments WHERE account_id=$1',aid)==0
            assert await pool.fetchval('SELECT count(*) FROM account_sources WHERE account_id=$1',aid)==0
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE id=$1',mid)==1
            assert await pool.fetchval('SELECT NOT enabled AND archived_at IS NOT NULL FROM accounts WHERE id=$1',aid)
            # A new runtime reconstructs eligible accounts from persisted sessions.
            assert await pool.fetchval('SELECT count(*) FROM accounts a JOIN account_sessions s ON s.account_id=a.id WHERE a.id=$1 AND a.enabled',aid)==0
            with pytest.raises(Exception) as exc:
                await onboarding.login_start(aid,onboarding.LoginStart(phone='+880123456789'),request)
            assert exc.value.status_code==403
        finally:
            await service.close()
            await runtime.close()
            await pool.close()
    asyncio.run(scenario())
