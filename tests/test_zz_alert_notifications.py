import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock
import asyncpg
import httpx
import pytest
from signalflex import notifications
from signalflex.settings import defaults

@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')
def test_active_and_recovery_notifications_deduplicate_and_email_survives_telegram_failure(monkeypatch):
    async def scenario():
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        try:
            config=defaults()
            config['telegram'].update(enabled=True,bot_token='test-token',chat_id='123')
            config['email'].update(enabled=True,host='smtp.example.test',username='user',password='test',from_address='sender@example.test')
            monkeypatch.setenv('OWNER_EMAIL','owner@gmail.com')
            monkeypatch.setattr(notifications,'operational_settings',AsyncMock(return_value=config))
            email=Mock()
            monkeypatch.setattr(notifications,'send_email',email)
            response=httpx.Response(200,json={'ok':True},request=httpx.Request('POST','https://example.test'))
            http=SimpleNamespace(post=AsyncMock(return_value=response))
            aid=await pool.fetchval("INSERT INTO alerts(kind) VALUES('collector_error') RETURNING id")
            await notifications.deliver_due(pool,http)
            await notifications.deliver_due(pool,http)
            assert await pool.fetchval("SELECT severity FROM alerts WHERE id=$1",aid)=='critical'
            active=[call.kwargs['json']['text'] for call in http.post.await_args_list if f'#{aid} ' in call.kwargs['json']['text']]
            assert len(active)==1 and 'CRITICAL' in active[0]
            await pool.execute("UPDATE alerts SET resolved_at=now()-interval '5 minutes' WHERE id=$1",aid)
            await notifications.deliver_due(pool,http)
            await notifications.deliver_due(pool,http)
            messages=[call.kwargs['json']['text'] for call in http.post.await_args_list if f'#{aid} ' in call.kwargs['json']['text']]
            assert len(messages)==2 and 'RESOLVED' in messages[1]
            assert await pool.fetchval('SELECT count(*) FROM alert_notifications WHERE alert_id=$1 AND sent_at IS NOT NULL',aid)==4
            failed=await pool.fetchval("INSERT INTO alerts(kind) VALUES('runtime_failure') RETURNING id")
            http.post.side_effect=httpx.ConnectError('test provider unavailable')
            await notifications.deliver_due(pool,http)
            assert await pool.fetchval("SELECT severity FROM alerts WHERE id=$1",failed)=='critical'
            assert await pool.fetchval("SELECT sent_at IS NOT NULL FROM alert_notifications WHERE alert_id=$1 AND channel='email' AND phase='active'",failed)
            assert not await pool.fetchval("SELECT sent_at IS NOT NULL FROM alert_notifications WHERE alert_id=$1 AND channel='telegram' AND phase='active'",failed)
        finally:
            await pool.close()
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')
def test_flapping_alert_is_merged_and_email_is_critical_only(monkeypatch):
    async def scenario():
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        try:
            config=defaults()
            config['telegram'].update(enabled=True,bot_token='test-token',chat_id='123')
            config['email'].update(enabled=True,host='smtp.example.test',username='user',password='test',from_address='sender@example.test')
            monkeypatch.setenv('OWNER_EMAIL','owner@gmail.com')
            monkeypatch.setattr(notifications,'operational_settings',AsyncMock(return_value=config))
            email=Mock()
            monkeypatch.setattr(notifications,'send_email',email)
            response=httpx.Response(200,json={'ok':True},request=httpx.Request('POST','https://example.test'))
            http=SimpleNamespace(post=AsyncMock(return_value=response))
            await pool.execute('UPDATE alerts SET resolved_at=now()-interval \'1 day\' WHERE resolved_at IS NULL')
            await notifications.deliver_due(pool,http)
            http.post.reset_mock(); email.reset_mock()
            first=await pool.fetchval("INSERT INTO alerts(kind,details) VALUES('collector_error','{\"account\":\"flap\"}') RETURNING id")
            await notifications.deliver_due(pool,http)
            assert http.post.await_count==1 and email.call_count==1
            await pool.execute('UPDATE alerts SET resolved_at=now() WHERE id=$1',first)
            second=await pool.fetchval("INSERT INTO alerts(kind,details) VALUES('collector_error','{\"account\":\"flap\"}') RETURNING id")
            await notifications.deliver_due(pool,http)
            assert http.post.await_count==1 and email.call_count==1
            assert await pool.fetchval("SELECT count(*) FROM alert_notifications WHERE alert_id=ANY($1::bigint[]) AND last_error='merged_with_earlier_alert'",[first,second])==4
            warn=await pool.fetchval("INSERT INTO alerts(kind) VALUES('delivery_slow') RETURNING id")
            await notifications.deliver_due(pool,http)
            assert await pool.fetchval("SELECT severity FROM alerts WHERE id=$1",warn)=='warning'
            assert http.post.await_count==2 and email.call_count==1
            assert not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM alert_notifications WHERE alert_id=$1 AND channel='email')",warn)
            await pool.execute("UPDATE alerts SET resolved_at=now()-interval '5 minutes' WHERE id=$1",second)
            await notifications.deliver_due(pool,http)
            assert 'RESOLVED #%d'%second in http.post.await_args.kwargs['json']['text']
        finally:
            await pool.close()
    asyncio.run(scenario())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')
def test_slow_delivery_raises_and_resolves():
    from signalflex.runtime import Runtime
    async def scenario():
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        try:
            runtime=Runtime(pool)
            await pool.execute("UPDATE deliveries SET delivered_at=delivered_at-interval '1 day' WHERE delivered_at>now()-interval '10 minutes'")
            source=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-99887766,'slow') RETURNING id")
            ids=[]
            for n in range(3):
                mid=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at) VALUES($1,$2,now()-interval '90 seconds') RETURNING id",source,n+1)
                ids.append(await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,status,delivered_at) VALUES($1,-1,'delivered',now()) RETURNING id",mid))
            await runtime.check_delivery_delay()
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='delivery_slow' AND resolved_at IS NULL")==1
            await pool.execute("UPDATE deliveries SET delivered_at=now()-interval '1 hour' WHERE id=ANY($1::bigint[])",ids)
            await runtime.check_delivery_delay()
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='delivery_slow' AND resolved_at IS NULL")==0
        finally:
            await pool.close()
    asyncio.run(scenario())
