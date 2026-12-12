import asyncio
import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncpg
import pytest
from signalflex.delivery import run_worker
from signalflex.outbox import PostgresDeliveryStore

pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')


def test_cancel_waiting_message_lock_requeues_without_attempt_penalty_and_success_resolves_matching_bot(monkeypatch):
    async def scenario():
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'],min_size=1,max_size=6)
        suffix=uuid.uuid4().hex[:10];peer=-int(suffix,16)
        owner=await pool.fetchval("SELECT id FROM team_users WHERE role='owner'")
        account=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref,owner_user_id) VALUES($1,'test',$2) RETURNING id",'guard_'+suffix,owner)
        source=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES($1,'Guard test') RETURNING id",peer)
        await pool.execute('INSERT INTO account_sources VALUES($1,$2)',account,source)
        mid=await pool.fetchval('INSERT INTO messages(source_id,telegram_message_id,posted_at) VALUES($1,1,now()) RETURNING id',source)
        did=await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,sender_type,sender_id) VALUES($1,$2,'bot',42) RETURNING id",mid,peer-1)
        store=PostgresDeliveryStore(pool,destination=lambda:peer-1)
        transport=SimpleNamespace(send=AsyncMock(return_value=101))
        lock=await pool.acquire()
        await lock.execute('SELECT pg_advisory_lock($1::bigint)',-mid)
        # Simulate a successor claiming the same row before stale cleanup.
        original=await pool.fetchrow("UPDATE deliveries SET status='sending',claimed_at=now() WHERE id=$1 RETURNING *",did)
        await pool.execute("UPDATE deliveries SET claimed_at=claimed_at+interval '1 second' WHERE id=$1",did)
        await store.release_unstarted(original)
        assert await pool.fetchval("SELECT status FROM deliveries WHERE id=$1",did)=='sending'
        await pool.execute("UPDATE deliveries SET status='pending',claimed_at=NULL WHERE id=$1",did)
        task=asyncio.create_task(run_worker(store,transport))
        try:
            async with asyncio.timeout(2):
                while await pool.fetchval('SELECT status FROM deliveries WHERE id=$1',did)!='sending':await asyncio.sleep(.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
            state=await pool.fetchrow('SELECT status,attempt_count,claimed_at FROM deliveries WHERE id=$1',did)
            assert state['status']=='pending' and state['attempt_count']==0 and state['claimed_at'] is None
            transport.send.assert_not_awaited()
            await lock.execute('SELECT pg_advisory_unlock($1::bigint)',-mid)
            await pool.release(lock);lock=None
            ids=[]
            for bot,dest in [(42,peer-1),(99,peer-1),(42,peer-2)]:
                ids.append(await pool.fetchval("INSERT INTO alerts(kind,details) VALUES('bot_unavailable',jsonb_build_object('bot_id',$1::bigint,'destination_peer_id',$2::bigint)) RETURNING id",bot,dest))
            task=asyncio.create_task(run_worker(store,transport))
            async with asyncio.timeout(2):
                while await pool.fetchval('SELECT status FROM deliveries WHERE id=$1',did)!='delivered':await asyncio.sleep(.01)
            resolved=[await pool.fetchval('SELECT resolved_at IS NOT NULL FROM alerts WHERE id=$1',aid) for aid in ids]
            assert resolved==[True,False,False]
            assert transport.send.await_count==1
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            if lock:
                await lock.execute('SELECT pg_advisory_unlock($1::bigint)',-mid)
                await pool.release(lock)
            await pool.close()
    asyncio.run(scenario())
