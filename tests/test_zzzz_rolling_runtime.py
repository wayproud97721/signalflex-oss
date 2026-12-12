"""Two real PostgreSQL lock contenders, with all external workers replaced."""
import asyncio
import os
from unittest.mock import AsyncMock
import asyncpg
import pytest
from signalflex.runtime import Runtime
import signalflex.runtime as runtime_module

pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')

async def idle(*args, **kwargs):
    await asyncio.Event().wait()

def test_rolling_start_standby_does_not_run_workers_and_takes_over_after_release(monkeypatch):
    async def scenario():
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'],min_size=1,max_size=5)
        recover=AsyncMock()
        monkeypatch.setattr(runtime_module.PostgresDeliveryStore,'recover',recover)
        monkeypatch.setattr(runtime_module,'run_worker',idle)
        monkeypatch.setattr(runtime_module,'run_notifications',idle)
        monkeypatch.setattr(runtime_module,'run_heartbeat',idle)
        monkeypatch.setattr(Runtime,'supervise',idle)
        first,second=Runtime(pool),Runtime(pool)
        try:
            assert await first.start() is True
            assert await second.start() is False
            assert second.status=='standby' and second.lock is None
            assert second.worker is None and second.notifications is None and second.supervisor is None
            assert recover.await_count==1
            second.watcher=asyncio.create_task(second.watch())
            await first.close()
            async with asyncio.timeout(4):
                while second.worker is None: await asyncio.sleep(.02)
            assert second.worker is not None and recover.await_count==2
            async with pool.acquire() as probe:
                assert not await probe.fetchval('SELECT pg_try_advisory_lock(78241022)')
        finally:
            await first.close()
            await second.close()
            await pool.close()
    asyncio.run(scenario())


def test_api_serves_honest_standby_health_and_rejects_mutations(monkeypatch):
    from fastapi.testclient import TestClient
    from signalflex.api import app
    monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
    monkeypatch.setenv('AUTH_MODE','development')
    monkeypatch.setenv('DASHBOARD_TOKEN','standby-test')
    monkeypatch.setattr(runtime_module,'run_worker',idle)
    monkeypatch.setattr(runtime_module,'run_notifications',idle)
    monkeypatch.setattr(runtime_module,'run_heartbeat',idle)
    monkeypatch.setattr(Runtime,'supervise',idle)
    # A dedicated synchronous event loop keeps the incumbent DB session open.
    loop=asyncio.new_event_loop()
    incumbent=loop.run_until_complete(asyncpg.connect(os.environ['TEST_DATABASE_URL']))
    loop.run_until_complete(incumbent.execute('SELECT pg_advisory_lock(78241022)'))
    try:
        with TestClient(app) as client:
            health=client.get('/health/ready')
            assert health.status_code==200 and health.json()=={'status':'standby','singleton_owner':False,'worker_ready':False}
            assert client.get('/health/worker').status_code==503
            headers={'Authorization':'Bearer standby-test'}
            assert client.get('/api/session',headers=headers).status_code==200
            response=client.post('/api/accounts',headers=headers,json={'label':'must_not_be_created_on_standby'})
            assert response.status_code==503 and response.headers['retry-after']=='2'
            assert client.get('/api/accounts/1/dialogs',headers=headers).status_code==503
            assert client.portal.call(app.state.pool.fetchval,"SELECT count(*) FROM accounts WHERE label='must_not_be_created_on_standby'")==0
    finally:
        loop.run_until_complete(incumbent.close())
        loop.close()


def test_takeover_recovers_standby_posts_once_after_incumbent_drains(monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from uuid import uuid4
    from telethon import types
    from signalflex.collector import Collector
    from signalflex.store import PostgresCaptureStore

    async def scenario():
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=6)
        for name in ('run_worker', 'run_edit_worker', 'run_notifications', 'run_heartbeat',
                     'run_retention', 'run_chatter_cleanup', 'run_daily_summary'):
            monkeypatch.setattr(runtime_module, name, idle)
        monkeypatch.setattr('signalflex.bot_delivery.keep_warm', idle)
        monkeypatch.setattr('signalflex.ai_analysis.run_source_watcher', idle)
        monkeypatch.setattr(runtime_module.PostgresDeliveryStore, 'recover', AsyncMock())
        monkeypatch.setattr(runtime_module, 'recover_edits', AsyncMock())
        monkeypatch.setattr(runtime_module.recovery_history, 'interrupt_unfinished', AsyncMock())
        monkeypatch.setattr('signalflex.routing.routes_for_source', AsyncMock(return_value=[]))
        first, second = Runtime(pool), Runtime(pool)
        monkeypatch.setattr(second, 'incident', AsyncMock())
        draining, release, recovered = asyncio.Event(), asyncio.Event(), asyncio.Event()
        history, checkpoints, phases = [], [], []
        label, peer = uuid4().hex, -(1 + uuid4().int % 100000000)

        async def messages(entity, *, min_id, reverse, limit):
            checkpoints.append(min_id)
            for mid in history:
                if mid > min_id:
                    yield SimpleNamespace(id=mid, peer_id=types.PeerChat(-peer), entities=[],
                        date=datetime.now(timezone.utc), message=f'synthetic {mid}', media=None)

        async def incumbent():
            try:
                await idle()
            finally:
                draining.set()
                await release.wait()
                phases.append('drained')

        async def successor():
            phases.append('acquired')
            client = SimpleNamespace(get_input_entity=AsyncMock(return_value=types.InputPeerChat(-peer)),
                                     iter_messages=messages)
            collector = Collector(client, label, {peer}, store)
            await collector.recover(peer)
            await collector.recover(peer)
            recovered.set()
            await idle()

        monkeypatch.setattr(first, 'supervise', incumbent)
        monkeypatch.setattr(second, 'supervise', successor)
        conn = await pool.acquire()
        transaction = conn.transaction()
        await transaction.start()
        close_task = None
        try:
            # The collector uses real SQL in a rollback-only test transaction.
            store = PostgresCaptureStore(SimpleNamespace(acquire=lambda: nullcontext(conn)), peer - 1)
            account = await conn.fetchval('INSERT INTO accounts(label,session_secret_ref) VALUES($1,$1) RETURNING id', label)
            source = await conn.fetchval('INSERT INTO sources(telegram_peer_id,title) VALUES($1,$2) RETURNING id', peer, label)
            await conn.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2)', account, source)
            await conn.execute('INSERT INTO checkpoints(account_id,source_id,last_message_id) VALUES($1,$2,10)', account, source)
            assert await first.start()
            assert not await second.start()
            second.watcher = asyncio.create_task(second.watch())
            close_task = asyncio.create_task(first.close())
            await asyncio.wait_for(draining.wait(), 2)
            history.extend([11, 12])
            await asyncio.sleep(.35)
            assert second.lock is None and second.worker is None and not checkpoints
            start = asyncio.get_running_loop().time()
            release.set()
            await close_task
            await asyncio.wait_for(recovered.wait(), 1.8)
            print(f'Drain release to recovery: {asyncio.get_running_loop().time() - start:.3f}s')
            assert phases == ['drained', 'acquired']
            assert checkpoints == [10, 12]
            rows = await conn.fetch("""SELECT m.telegram_message_id,d.status FROM messages m
                JOIN deliveries d ON d.message_id=m.id WHERE m.source_id=$1 ORDER BY 1""", source)
            assert list(map(tuple, rows)) == [(11, 'pending'), (12, 'pending')]
            # Run the production delivery loop with a local receipt sink. Isolate
            # other tests' pending rows inside this rollback-only transaction.
            from signalflex.delivery import run_worker
            await conn.execute("UPDATE deliveries SET next_attempt_at=now()+interval '1 day' WHERE status='pending' AND message_id NOT IN (SELECT id FROM messages WHERE source_id=$1)", source)
            await conn.execute('UPDATE accounts SET owner_user_id=1,enabled=true WHERE id=$1', account)
            await conn.execute('UPDATE sources SET enabled=true WHERE id=$1', source)
            outbox = runtime_module.PostgresDeliveryStore(
                SimpleNamespace(fetchrow=conn.fetchrow, execute=conn.execute, acquire=lambda: nullcontext(conn)),
                destination=lambda: peer - 1)
            sent = []

            async def send(job):
                assert job['destination_peer_id'] == peer - 1
                sent.append(job['message_id'])
                return 800 + len(sent)

            class Drained(Exception):
                pass

            async def claim_until_empty():
                job = await claim()
                if job is None:
                    raise Drained
                return job

            claim = outbox.claim
            outbox.claim = claim_until_empty
            with pytest.raises(Drained):
                await run_worker(outbox, SimpleNamespace(send=send))
            assert len(set(sent)) == len(sent) == 2
            assert await conn.fetchval('''SELECT count(*) FROM deliveries d JOIN messages m
                ON m.id=d.message_id WHERE m.source_id=$1 AND d.status='delivered'
                AND d.attempt_count=1 AND d.destination_message_id IN (801,802)''', source) == 2
            # Loss of the dedicated session must cancel workers without a scan or watcher retry.
            worker = second.worker
            second.lock.terminate()
            async with asyncio.timeout(1):
                while not worker.done():
                    await asyncio.sleep(.01)
            assert worker.cancelled() and not second.delivery_enabled
        finally:
            release.set()
            if close_task:
                await close_task
            await first.close()
            await second.close()
            await transaction.rollback()
            await pool.release(conn)
            await pool.close()

    asyncio.run(scenario())
