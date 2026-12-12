"""Run against a dedicated disposable DB, never a production DATABASE_URL."""
import asyncio
from telethon import types
import os
import json
from pathlib import Path
from datetime import datetime, timezone
from types import SimpleNamespace
import asyncpg
import pytest
from signalflex.migrate import migrate
from signalflex.store import PostgresCaptureStore
from signalflex.outbox import PostgresDeliveryStore


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_migrations_dedup_claims_recovery_and_rollback(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        await migrate()  # Idempotent checksum-verified replay.
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1,max_size=5)
        try:
            assert await pool.fetchval('SELECT count(*) FROM schema_migrations') == len(list(Path('migrations').glob('[0-9]*.sql')))
            async with pool.acquire() as conn:
                transaction=conn.transaction()
                await transaction.start()
                try:
                    for kind,severity in [('runtime_failure','critical'),('media_incomplete','critical'),('edit_backlog','warning')]:
                        assert await conn.fetchval("INSERT INTO alerts(kind,details) VALUES($1,'{}') RETURNING severity",kind)==severity
                finally:
                    await transaction.rollback()

            await pool.execute("INSERT INTO team_users(email,role) VALUES('development@gmail.com','owner')")
            await pool.execute("INSERT INTO accounts(label,session_secret_ref) VALUES('a','SESSION_A'),('b','SESSION_B')")
            await pool.execute('UPDATE accounts SET owner_user_id=1')
            await pool.execute("INSERT INTO sources(telegram_peer_id,title) VALUES(-1001,'Test')")
            await pool.execute('INSERT INTO account_sources SELECT a.id,s.id FROM accounts a CROSS JOIN sources s')
            store = PostgresCaptureStore(pool,-2001)
            message = SimpleNamespace(peer_id=types.PeerChat(1001),id=1,date=datetime.now(timezone.utc),message='ðŸ˜€ signal',entities=[],media=None)
            assert sorted(await asyncio.gather(store.capture('a',-1001,message,advance=True),store.capture('b',-1001,message,advance=True))) == [0,1]
            assert await pool.fetchval('SELECT count(*) FROM messages') == 1
            assert await pool.fetchval('SELECT count(*) FROM deliveries') == 1
            from signalflex.management import recent_alerts
            async with pool.acquire() as conn:
                transaction = conn.transaction()
                await transaction.start()
                try:
                    delivery_id = await conn.fetchval('SELECT id FROM deliveries')
                    for identifier in (delivery_id, 'obsolete', None):
                        await conn.execute(
                            "INSERT INTO alerts(kind,details) VALUES('media_incomplete',$1::jsonb)",
                            json.dumps({'delivery_id': identifier, 'reason': 'Attachment unavailable'}))
                    rows = await recent_alerts(conn)
                    assert [r['source_title'] for r in rows[:3]] == [None, None, 'Test']
                    assert json.loads(rows[2]['details'])['reason'] == 'Attachment unavailable'
                finally:
                    await transaction.rollback()
            original_account=await pool.fetchval('SELECT captured_by_account_id FROM messages WHERE telegram_message_id=1')
            assert original_account is not None
            other_label=await pool.fetchval('SELECT label FROM accounts WHERE id<>$1 LIMIT 1',original_account)
            assert await store.capture(other_label,-1001,message,advance=True) == 0
            service=SimpleNamespace(peer_id=types.PeerChat(1001),id=2,message='',media=None)
            assert await store.capture('a',-1001,service,advance=False) == 0
            assert await pool.fetchval('SELECT captured_by_account_id FROM messages WHERE telegram_message_id=1') == original_account
            assert await store.checkpoint('a',-1001) == 1
            outbox = PostgresDeliveryStore(pool)
            jobs = await asyncio.gather(outbox.claim(),outbox.claim())
            assert sum(j is not None for j in jobs) == 1
            await outbox.recover()
            assert await pool.fetchval('SELECT status FROM deliveries') == 'uncertain'
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='delivery_uncertain'") == 1
            await outbox.recover()
            assert await pool.fetchval('SELECT count(*) FROM alerts') == 1
            # Force an outbox constraint failure after message insertion.
            bad_store = PostgresCaptureStore(pool,None)
            message.id=2
            with pytest.raises(asyncpg.NotNullViolationError):
                await bad_store.capture('a',-1001,message,advance=True)
            assert await pool.fetchval('SELECT count(*) FROM messages') == 1
            assert await store.checkpoint('a',-1001) == 1
            # Album snapshots are one atomic queue item even with overlapping
            # account capture; checkpoints advance to the last member only.
            album = [SimpleNamespace(peer_id=types.PeerChat(1001),id=i,date=datetime.now(timezone.utc),message='Chart caption',
                entities=[],media=SimpleNamespace(),photo=SimpleNamespace(peer_id=types.PeerChat(1001),id=i*10),document=None,
                grouped_id=888,noforwards=False) for i in (10,11)]
            assert sorted(await asyncio.gather(store.capture_album('a',-1001,album),store.capture_album('b',-1001,album))) == [0,1]
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE telegram_grouped_id=888') == 1
            reference = json.loads(await pool.fetchval('SELECT media_reference FROM messages WHERE telegram_grouped_id=888'))
            assert [m['message_id'] for m in reference['members']] == [10,11]
            assert await store.checkpoint('a',-1001) == 11
            assert await store.checkpoint('b',-1001) == 11
            album_job = await outbox.claim()
            assert album_job is not None
            await outbox.delivered(album_job,[100,101])
            assert await pool.fetchval('SELECT destination_message_ids FROM deliveries WHERE id=$1',album_job['id'])==[100,101]
            partial_album = [SimpleNamespace(**{**vars(m),'id':m.id+10,'grouped_id':889}) for m in album]
            await store.capture_album('a',-1001,partial_album)
            partial_job=await outbox.claim()
            await outbox.uncertain(partial_job,[201])
            partial=await pool.fetchrow('SELECT status,destination_message_ids FROM deliveries WHERE id=$1',partial_job['id'])
            assert partial['status']=='uncertain' and partial['destination_message_ids']==[201]
            # Burst above the 200/hour target validates DB throughput only,
            # not Telegram delivery latency or real network acceptance.
            semaphore=asyncio.Semaphore(10)
            async def capture_duplicate(i):
                m=SimpleNamespace(peer_id=types.PeerChat(1001),id=i,date=datetime.now(timezone.utc),message='load',entities=[],media=None)
                async with semaphore:
                    await asyncio.gather(store.capture('a',-1001,m,advance=True),store.capture('b',-1001,m,advance=True))
            await asyncio.gather(*(capture_duplicate(i) for i in range(10000,10200)))
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE telegram_message_id>=10000') == 200
            claimed=[]
            async def drain():
                while True:
                    job=await outbox.claim()
                    if job is None:
                        return
                    claimed.append(job['id'])
                    await outbox.delivered(job,job['id']+100000)
            await asyncio.gather(*(drain() for _ in range(5)))
            assert len(claimed)==200 and len(set(claimed))==200
            p95=await pool.fetchval('''SELECT percentile_cont(.95) WITHIN GROUP
                (ORDER BY extract(epoch FROM d.delivered_at-m.captured_at))
                FROM messages m JOIN deliveries d ON d.message_id=m.id WHERE m.telegram_message_id>=10000''')
            assert p95 < 60
            print(f'Database-only synthetic burst: 200 unique messages; p95 {p95:.3f}s')
        finally:
            await pool.close()
    asyncio.run(scenario())


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_api_lifecycle_and_real_dashboard_queries(monkeypatch):
    from fastapi.testclient import TestClient
    from cryptography.fernet import Fernet
    from signalflex.api import app
    monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('AUTH_MODE','development')
    monkeypatch.setenv('DASHBOARD_TOKEN','integration-only')
    for name in ('HEARTBEAT_URL','ALERT_BOT_TOKEN','SMTP_HOST'):
        monkeypatch.delenv(name,raising=False)
    asyncio.run(migrate())
    with TestClient(app) as client:
        assert client.get('/health/live').status_code==200
        assert client.get('/health/ready').status_code==200
        assert client.get('/api/overview').status_code==401
        headers={'Authorization':'Bearer integration-only'}
        assert client.get('/api/operational-settings').status_code==401
        assert client.put('/api/operational-settings',json={'policy':{'retry_limit':3}}).status_code==401
        operational={'telegram':{'enabled':False,'bot_token':'123456:'+'x'*30,'chat_id':'-123'},'policy':{'retry_limit':7}}
        saved=client.put('/api/operational-settings',headers=headers,json=operational)
        assert saved.status_code==200,saved.text
        assert 'x'*30 not in saved.text
        settings=client.get('/api/operational-settings',headers=headers).json()
        assert settings['telegram']['token_configured'] and settings['policy']['retry_limit']==7
        assert 'bot_token' not in settings['telegram']
        for path in ('overview','settings','history','alerts','accounts','sources','mappings','recovery'):
            response=client.get('/api/'+path,headers=headers)
            assert response.status_code==200,(path,response.text)
            assert response.headers['cache-control']=='no-store'
        status=client.get('/api/settings',headers=headers).json()
        assert not status['telegram_enabled']
        assert status['runtime'] in ('starting','configuration_ready')
        uncertain=client.get('/api/deliveries?status=uncertain',headers=headers).json()
        partial=next(row for row in uncertain if row['destination_message_ids']==[201])
        path=f"/api/deliveries/{partial['id']}/reconcile"
        assert client.post(path,headers=headers,json={'destination_message_id':201,'reason':'Verified in destination'}).status_code==422
        assert client.post(path,headers=headers,json={'destination_message_ids':[201,202],'reason':'Verified both album images'}).status_code==200
        delivered=client.get('/api/history',headers=headers,params={'before':partial['message_id']+1,'status':'delivered'}).json()
        assert next(row for row in delivered if row['delivery_id']==partial['id'])['destination_message_ids']==[201,202]
        account_id=client.get('/api/accounts',headers=headers).json()[0]['id']
        filtered=client.get('/api/history',headers=headers,params={'account':account_id,'posted_from':'2000-01-01T00:00:00Z','posted_before':'2100-01-01T00:00:00Z'})
        assert filtered.status_code==200
        assert all(row['captured_by_account_id']==account_id for row in filtered.json())
        assert client.get('/api/history',headers=headers,params={'posted_from':'2100-01-01T00:00:00Z'}).json()==[]
        # Real DB-backed encrypted credential write does not return its secret.
        payload={'api_id':12345,'api_hash':'a'*32}
        response=client.put('/api/setup/telegram-api',headers=headers,json=payload)
        assert response.status_code==200
        assert 'a'*32 not in response.text
        assert client.get('/api/settings',headers=headers).json()['api_configured']
        assert client.put('/api/setup/activation',headers=headers,json={'enabled':True}).status_code==409
        assert client.put('/api/setup/telegram-api',headers={**headers,'Origin':'https://attacker.invalid'},json=payload).status_code==403
    assert app.state.runtime.status=='stopped'


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL test database required')
def test_configuration_lifecycle_retains_history_and_clears_sender(monkeypatch):
    from fastapi.testclient import TestClient
    from cryptography.fernet import Fernet
    from signalflex.api import app
    monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('AUTH_MODE','development')
    monkeypatch.setenv('DASHBOARD_TOKEN','lifecycle-test')
    from unittest.mock import AsyncMock
    monkeypatch.setattr('signalflex.management.validate_source',AsyncMock())
    async def reset_test_settings():
        conn=await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        try:
            await conn.execute('DELETE FROM app_settings')
        finally:
            await conn.close()
    asyncio.run(reset_test_settings())
    with TestClient(app) as client:
        h={'Authorization':'Bearer lifecycle-test'}
        account=client.post('/api/accounts',headers=h,json={'label':'lifecycle'}).json()['id']
        source=client.post('/api/sources',headers=h,json={'title':'Lifecycle source','peer_id':'-555999','account_id':account}).json()['id']
        assert client.patch(f'/api/accounts/{account}',headers=h,json={'label':'renamed'}).status_code==200
        assert client.patch(f'/api/sources/{source}',headers=h,json={'title':'Renamed source'}).status_code==200
        async def seed():
            p=app.state.pool
            await p.execute("INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id) VALUES($1,'test-placeholder',555999)",account)
            await p.execute("INSERT INTO app_settings(key,value) VALUES('destination','-555888'),('delivery_account',$1) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",str(account))
            await p.execute("INSERT INTO messages(source_id,telegram_message_id,posted_at,text) VALUES($1,1,now(),'preserved')",source)
        client.portal.call(seed)
        assert client.post(f'/api/accounts/{account}/disconnect',headers=h).status_code==200
        assert client.get('/api/settings',headers=h).json()['destination'] is None
        assert client.delete(f'/api/sources/{source}',headers=h).status_code==200
        assert all(r['id']!=source for r in client.get('/api/sources',headers=h).json())
        assert client.portal.call(app.state.pool.fetchval,'SELECT count(*) FROM messages WHERE source_id=$1',source)==1
        assert client.delete(f'/api/accounts/{account}',headers=h).status_code==200
        assert client.post(f'/api/accounts/{account}/login/start',headers=h,json={'phone':'+880123456789'}).status_code==403
        assert client.post('/api/accounts',headers=h,json={'label':'renamed'}).status_code==201
        restored=client.post('/api/sources',headers=h,json={'title':'Restored','peer_id':'-555999','account_id':account})
        assert restored.status_code==201 and restored.json()['id']==source and not restored.json()['enabled']
        assert client.delete('/api/setup/destination',headers=h).status_code==200


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_concurrent_albums_handle_both_unique_indexes():
    async def scenario():
        import uuid
        from signalflex.store import PostgresCaptureStore
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'],min_size=8,max_size=8)
        suffix=uuid.uuid4().hex[:10]
        labels=['album_a_'+suffix,'album_b_'+suffix]
        peer=-int(uuid.uuid4().int%10**12+1)
        source=None
        try:
            source=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES($1,'Album race regression') RETURNING id",peer)
            for label in labels:
                account=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES($1,$1) RETURNING id",label)
                await pool.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2)',account,source)
            store=PostgresCaptureStore(pool,-987654,77)
            for batch in range(20):
                album=[SimpleNamespace(peer_id=types.PeerChat(-peer),id=batch*2+i,date=datetime.now(timezone.utc),
                    message='caption',entities=[],media=SimpleNamespace(),photo=SimpleNamespace(id=batch*2+i),
                    document=None,grouped_id=1000+batch,noforwards=False) for i in (1,2)]
                # Eight collectors contend for a fresh pair of unique keys.
                results=await asyncio.gather(*(store.capture_album(labels[i%2],peer,album) for i in range(8)))
                assert sorted(results)==[0]*7+[1]
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE source_id=$1',source)==20
            assert await pool.fetchval('SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.source_id=$1',source)==20
            assert await pool.fetchval('SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.source_id=$1 AND d.destination_thread_id=77',source)==20
            moved=PostgresCaptureStore(pool,-987654,88)
            assert await moved.capture_album(labels[0],peer,album)==0
            assert await pool.fetchval('SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.source_id=$1 AND d.destination_thread_id=88',source)==0
            assert await store.checkpoint(labels[0],peer)==40
            assert await store.checkpoint(labels[1],peer)==40
            # Same message ID claiming a different group must not corrupt the first album.
            conflicting=[SimpleNamespace(**{**vars(m),'grouped_id':9999}) for m in album]
            with pytest.raises(ValueError,match='Conflicting source message'):
                await store.capture_album(labels[0],peer,conflicting)
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE source_id=$1',source)==20
            # A new member after the checkpoint is a suffix, not an entire revision.
            for delivered, start in [(False, 41), (True, 44)]:
                photos = [SimpleNamespace(**{**vars(album[0]), 'id': i, 'grouped_id': start,
                    'message': 'original caption' if i == start else ''}) for i in range(start, start+3)]
                await store.capture_album(labels[0], peer, photos[:2])
                mid = await pool.fetchval('SELECT id FROM messages WHERE source_id=$1 AND telegram_grouped_id=$2', source, start)
                if delivered:
                    job = await pool.fetchrow("UPDATE deliveries SET status='sending',claimed_at=now() WHERE message_id=$1 RETURNING *", mid)
                    await PostgresDeliveryStore(pool).delivered(job, [423, 424])
                await asyncio.gather(store.capture_album(labels[0], peer, photos[2:]),
                                     store.capture_album(labels[1], peer, photos[:2]))
                await store.capture_album(labels[0], peer, photos[2:])
                row = await pool.fetchrow('SELECT * FROM messages WHERE id=$1', mid)
                members = json.loads(row['media_reference'])['members']
                assert [m['message_id'] for m in members] == [start, start+1, start+2]
                assert row['text'] == 'original caption' and row['revision'] == 2
                assert await store.checkpoint(labels[0],peer) == start+2
                assert await pool.fetchval("SELECT count(*) FROM edit_jobs WHERE message_id=$1 AND status='pending'", mid) == int(delivered)
                assert await pool.fetchval("SELECT count(*) FROM deliveries WHERE message_id=$1", mid) == 1
        finally:
            if source is not None:
                await pool.execute('DELETE FROM edit_jobs WHERE message_id IN (SELECT id FROM messages WHERE source_id=$1)',source)
                await pool.execute('DELETE FROM message_revisions WHERE message_id IN (SELECT id FROM messages WHERE source_id=$1)',source)
                await pool.execute('DELETE FROM deliveries WHERE message_id IN (SELECT id FROM messages WHERE source_id=$1)',source)
                await pool.execute('DELETE FROM messages WHERE source_id=$1',source)
                await pool.execute('DELETE FROM checkpoints WHERE source_id=$1',source)
                await pool.execute('DELETE FROM account_sources WHERE source_id=$1',source)
                await pool.execute('DELETE FROM sources WHERE id=$1',source)
            await pool.execute('DELETE FROM accounts WHERE label=ANY($1::text[])',labels)
            await pool.close()
    asyncio.run(scenario())
