"""Multiple destinations retain independent receipts without replaying capture."""
import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest
from telethon import types

from signalflex.store import PostgresCaptureStore
from signalflex.outbox import PostgresDeliveryStore
from signalflex.delivery import PermanentFailure


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_source_fanout_dedup_album_receipts_and_edits(monkeypatch):
    async def run():
        from signalflex.migrate import migrate
        from signalflex import routing
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        transaction = conn.transaction()
        await transaction.start()
        try:
            @asynccontextmanager
            async def acquire():
                yield conn
            pool = SimpleNamespace(acquire=acquire, fetchrow=conn.fetchrow,
                                   fetchval=conn.fetchval, execute=conn.execute, fetch=conn.fetch)
            suffix = uuid.uuid4().hex
            base = -(int(suffix[:10], 16) + 100)
            owner = await conn.fetchval("SELECT id FROM team_users WHERE role='owner'")
            if owner is None:
                owner = await conn.fetchval("INSERT INTO team_users(email,role) VALUES($1,'owner') RETURNING id", suffix+'@example.test')
            account = await conn.fetchval("INSERT INTO accounts(label,session_secret_ref,owner_user_id) VALUES($1,'test',$2) RETURNING id", suffix, owner)
            sources = []
            for index in range(4):
                source = await conn.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES($1,$2) RETURNING id", base-index, 'ABCD'[index])
                sources.append(source)
                await conn.execute('INSERT INTO account_sources VALUES($1,$2)', account, source)
            route_e = await conn.fetchval("INSERT INTO destination_routes(label,peer_id,verified_bot_id) VALUES('E',$1,42) RETURNING id", base-10)
            targets = {s: [{'id':None,'peer_id':base-99,'thread_id':None}] +
                       ([{'id':route_e,'peer_id':base-10,'thread_id':None}] if s in sources[:2] else []) for s in sources}
            async def routes(connection, source_id, *legacy):
                return targets[source_id]
            monkeypatch.setattr(routing, 'routes_for_source', routes)
            store = PostgresCaptureStore(pool, base-99)
            now = datetime.now(timezone.utc)
            messages = []
            for index in range(4):
                message = SimpleNamespace(peer_id=types.PeerChat(-(base-index)), id=1,
                    date=now, message='Original signal', entities=[], media=None, grouped_id=None)
                messages.append(message)
                assert await store.capture(suffix, base-index, message, advance=True) == 1
                assert await store.capture(suffix, base-index, message, advance=True) == 0
            rows = await conn.fetch('SELECT m.source_id,d.destination_peer_id,d.routing_id FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.source_id=ANY($1::bigint[])', sources)
            assert len(rows) == 6
            assert {(r['source_id'],r['destination_peer_id']) for r in rows} == {
                (s,t['peer_id']) for s in sources for t in targets[s]}
            # Adding the secondary group to C must not replay its old message.
            targets[sources[2]].append({'id':route_e,'peer_id':base-10,'thread_id':None})
            assert await store.capture(suffix, base-2, messages[2], advance=True) == 0
            assert await conn.fetchval('SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.source_id=$1', sources[2]) == 1
            # Primary and secondary each retain independently claimable work.
            await conn.execute("UPDATE deliveries SET next_attempt_at=now()+interval '1 day' WHERE message_id NOT IN(SELECT id FROM messages WHERE source_id=ANY($1::bigint[]))", sources)
            outbox = PostgresDeliveryStore(pool, destination=lambda:base-99)
            claimed = []
            for index in range(6):
                job = await outbox.claim()
                assert job is not None
                claimed.append(job)
                await outbox.delivered(job, 1000+index)
            assert len({j['id'] for j in claimed}) == 6
            messages[0].message = 'Updated target'
            messages[0].edit_date = now + timedelta(seconds=1)
            assert await store.edit(suffix, base, messages[0])
            assert await conn.fetchval('SELECT count(*) FROM edit_jobs e JOIN messages m ON m.id=e.message_id WHERE m.source_id=$1', sources[0]) == 2
            # Each album creates one independent, ordered receipt ledger per route.
            album = [SimpleNamespace(peer_id=types.PeerChat(-base),id=i,date=now,
                message='Caption' if i==10 else '',entities=[],media=SimpleNamespace(),
                photo=SimpleNamespace(id=i),document=None,grouped_id=76543,noforwards=False) for i in (10,11)]
            assert await store.capture_album(suffix,base,album) == 1
            for index in range(2):
                job = await outbox.claim()
                receipts = [2000+index*10,2001+index*10]
                await outbox.delivered(job,receipts)
                assert await conn.fetchval('SELECT destination_message_ids FROM deliveries WHERE id=$1',job['id']) == receipts
            assert await store.capture_album(suffix,base,album) == 0
            # Disabling a broken secondary retires only its pending work and
            # retains all known receipts; primary delivery/edits keep running.
            from signalflex import routing_api
            future=SimpleNamespace(**{**vars(messages[0]),'id':30,'message':'New signal'})
            assert await store.capture(suffix,base,future,advance=True)==1
            secondary=await conn.fetchval('''SELECT d.id FROM deliveries d JOIN messages m ON m.id=d.message_id
                WHERE m.source_id=$1 AND m.telegram_message_id=30 AND d.routing_id=$2''',sources[0],route_e)
            await conn.execute('UPDATE deliveries SET destination_message_ids=ARRAY[555]::bigint[] WHERE id=$1',secondary)
            request=SimpleNamespace(state=SimpleNamespace(principal={'role':'owner','email':'owner@example.test'}),
                app=SimpleNamespace(state=SimpleNamespace(pool=pool,runtime=SimpleNamespace(lifecycle_lock=asyncio.Lock()))))
            assert await routing_api.disable(route_e,request)=={'id':route_e,'enabled':False}
            stopped=await conn.fetchrow('SELECT status,destination_message_ids FROM deliveries WHERE id=$1',secondary)
            assert stopped['status']=='failed' and stopped['destination_message_ids']==[555]
            assert await conn.fetchval('''SELECT d.status FROM deliveries d JOIN messages m ON m.id=d.message_id
                WHERE m.source_id=$1 AND m.telegram_message_id=30 AND d.routing_id IS NULL''',sources[0])=='pending'
            assert await conn.fetchval('''SELECT e.status FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id
                JOIN messages m ON m.id=e.message_id WHERE m.source_id=$1 AND d.routing_id=$2''',sources[0],route_e)=='failed'
            assert await conn.fetchval('''SELECT e.status FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id
                JOIN messages m ON m.id=e.message_id WHERE m.source_id=$1 AND d.routing_id IS NULL''',sources[0])=='pending'
        finally:
            await transaction.rollback()
            await conn.close()
    asyncio.run(run())


def test_mapped_transport_rejects_disabled_route_before_any_telegram_call(monkeypatch):
    from signalflex.transport import TelegramTransport
    from signalflex import routing
    async def run():
        row = {'source_id':9}
        pool = SimpleNamespace(fetchrow=AsyncMock(return_value=row),fetch=AsyncMock(return_value=[{'label':'reader'}]))
        client = SimpleNamespace(get_entity=AsyncMock(),get_messages=AsyncMock())
        guard = AsyncMock(side_effect=PermanentFailure('Route disabled'))
        monkeypatch.setattr(routing,'assert_route',guard)
        with pytest.raises(PermanentFailure,match='disabled'):
            await TelegramTransport(pool,{'reader':client}).send({'id':1,'message_id':2,'destination_peer_id':-44,'destination_thread_id':8,'routing_id':3})
        guard.assert_awaited_once_with(pool,3,-44,8,9)
        client.get_entity.assert_not_awaited()
        client.get_messages.assert_not_awaited()
    asyncio.run(run())


def test_mapped_retry_verifies_saved_route_not_default_destination(monkeypatch):
    from signalflex.management import original_route_verified
    from signalflex import routing
    async def run():
        pool = SimpleNamespace(fetchval=AsyncMock(return_value=9))
        row = {'routing_id':3,'message_id':2,'destination_peer_id':-44,'destination_thread_id':8}
        guard = AsyncMock()
        monkeypatch.setattr(routing,'assert_route',guard)
        assert await original_route_verified(pool,row)
        guard.assert_awaited_once_with(pool,3,-44,8,9)
        guard.side_effect = PermanentFailure('Bot changed')
        assert not await original_route_verified(pool,row)
    asyncio.run(run())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_real_source_mapping_always_keeps_primary_and_selects_secondary(monkeypatch):
    async def run():
        from signalflex import routing
        from signalflex.migrate import migrate
        monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn=await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx=conn.transaction();await tx.start()
        try:
            suffix=uuid.uuid4().hex
            base=-(int(suffix[:10],16)+100)
            ids=[]
            for i in range(3):
                ids.append(await conn.fetchval("INSERT INTO sources(title,telegram_peer_id) VALUES($1,$2) RETURNING id",suffix+str(i),base-i))
            # Existing fixture routes must not influence this transaction.
            await conn.execute('UPDATE destination_routes SET enabled=false')
            e=await conn.fetchval("INSERT INTO destination_routes(label,peer_id,enabled,source_ids,verified_bot_id) VALUES('E',$1,true,$2,42) RETURNING id",base-10,ids[:2])
            monkeypatch.setattr(routing,'delivery_bot_configuration',AsyncMock(return_value={'id':42}))
            primary={'id':None,'peer_id':base-99,'thread_id':12}
            assert {r['id'] for r in await routing.routes_for_source(conn,ids[0],base-99,12)}=={None,e}
            assert {r['id'] for r in await routing.routes_for_source(conn,ids[1],base-99,12)}=={None,e}
            assert await routing.routes_for_source(conn,ids[2],base-99,12)==[primary]
            await routing.assert_route(conn,e,base-10,None,ids[0])
            with pytest.raises(PermanentFailure):await routing.assert_route(conn,e,base-10,None,ids[2])
            await conn.execute('UPDATE destination_routes SET enabled=false WHERE id=$1',e)
            assert await routing.routes_for_source(conn,ids[0],base-99,12)==[primary]
            with pytest.raises(PermanentFailure):await routing.assert_route(conn,e,base-10,None,ids[0])
            # Many enabled destinations: one gets every source, one gets a filtered list.
            everything=await conn.fetchval("INSERT INTO destination_routes(label,peer_id,enabled,all_sources,verified_bot_id,full_content) VALUES('All',$1,true,true,42,true) RETURNING id",base-11)
            await conn.execute('UPDATE destination_routes SET enabled=true WHERE id=$1',e)
            assert {r['id'] for r in await routing.routes_for_source(conn,ids[0],base-99,12)}=={None,e,everything}
            assert {r['id'] for r in await routing.routes_for_source(conn,ids[2],base-99,12)}=={None,everything}
            assert (await routing.assert_route(conn,everything,base-11,None,ids[2]))['full_content'] is True
            await conn.execute('UPDATE sources SET copying_restricted=true,enabled=false WHERE id=$1',ids[2])
            assert await routing.routes_for_source(conn,ids[2],base-99,12)==[primary]
            with pytest.raises(PermanentFailure):
                await routing.assert_route(conn,everything,base-11,None,ids[2])
            # The AI switch defaults on even for direct sources. Restriction,
            # not that default flag, determines whether the watcher sees them.
            from signalflex.ai_analysis import enabled_sources
            account = await conn.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES($1,'ref') RETURNING id", suffix)
            for source in ids:
                await conn.execute("INSERT INTO account_sources(account_id,source_id) VALUES($1,$2)", account, source)
            await conn.execute('UPDATE sources SET ai_analysis=true WHERE id=ANY($1)',ids)
            assert {s['id'] for s in await enabled_sources(conn)} & set(ids) == {ids[2]}
        finally:
            await tx.rollback();await conn.close()
    asyncio.run(run())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_history_pagination_keeps_both_destination_receipts_at_boundary(monkeypatch):
    async def run():
        from signalflex import management
        from signalflex.migrate import migrate
        monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn=await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx=conn.transaction();await tx.start()
        try:
            base=-(int(uuid.uuid4().hex[:10],16)+100)
            sid=await conn.fetchval("INSERT INTO sources(title,telegram_peer_id) VALUES('Page boundary',$1) RETURNING id",base)
            route=await conn.fetchval("INSERT INTO destination_routes(label,peer_id,verified_bot_id) VALUES('Secondary E',$1,42) RETURNING id",base-2)
            for i in range(55):
                mid=await conn.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at) VALUES($1,$2,now()) RETURNING id",sid,i+1)
                await conn.execute("INSERT INTO deliveries(message_id,destination_peer_id,status,destination_message_id) VALUES($1,$2,'delivered',$3)",mid,base-1,1000+i)
                if i<54:
                    await conn.execute("INSERT INTO deliveries(message_id,destination_peer_id,routing_id,status,destination_message_id) VALUES($1,$2,$3,'delivered',$4)",mid,base-2,route,2000+i)
            monkeypatch.setattr(management,'visible_account_ids',AsyncMock(return_value=None))
            request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=conn)))
            first=await management.history(request,source=sid)
            assert len(first)==101  # both receipts of the boundary source post
            oldest=first[-1]['id']
            assert sum(row['id']==oldest for row in first)==2
            second=await management.history(request,source=sid,before=oldest)
            assert len(second)==8
            assert len({row['delivery_id'] for row in first+second})==109
            assert not {row['delivery_id'] for row in first}.intersection(row['delivery_id'] for row in second)
            secondary=[row for row in first if row['routing_id'] is not None]
            assert all(row['destination_label']=='Secondary E' and row['destination_peer_id']==base-2 for row in secondary)
            primary=await management.history(request,source=sid,destination=base-1)
            assert len(primary)==55 and all(row['routing_id'] is None for row in primary)
        finally:
            await tx.rollback();await conn.close()
    asyncio.run(run())
