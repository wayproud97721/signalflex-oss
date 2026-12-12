import asyncio
import os
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from telethon import types
from signalflex.collector import Collector
from signalflex.revisions import content_hash


def test_revision_hash_entities_and_media_changes():
    assert content_hash('x','[]','{"b":2,"a":1}')==content_hash('x',[], '{"a":1,"b":2}')
    assert content_hash('TP1',[],None)!=content_hash('TP2',[],None)
    assert content_hash('x',[{'offset':0,'length':1}],None)!=content_hash('x',[],None)


def test_edit_event_fetches_latest_and_filters_private():
    async def run():
        message=SimpleNamespace(id=5,peer_id=types.PeerChannel(1),grouped_id=None)
        client=SimpleNamespace(get_messages=AsyncMock(return_value=message))
        store=SimpleNamespace(edit=AsyncMock())
        collector=Collector(client,'a',{-1000000000001},store,lambda peer:None)
        await collector.on_edit(SimpleNamespace(chat_id=123,message=SimpleNamespace(peer_id=types.PeerUser(123))))
        client.get_messages.assert_not_awaited()
        await collector.on_edit(SimpleNamespace(chat_id=-1000000000001,message=message))
        store.edit.assert_awaited_once_with('a',-1000000000001,message)
    asyncio.run(run())

@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='isolated PostgreSQL required')
def test_durable_revisions_duplicate_old_and_pending(monkeypatch):
    import asyncpg
    from signalflex.migrate import migrate
    from signalflex.store import PostgresCaptureStore
    from signalflex.edit_worker import process_edit
    async def run():
        monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL']);await migrate()
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        try:
            account=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES('edit_revision_case','EDIT_CASE') RETURNING id")
            second=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES('edit_revision_second','EDIT_SECOND') RETURNING id")
            source=await pool.fetchval("INSERT INTO sources(title,telegram_peer_id) VALUES('Edit test',-1000000999999) RETURNING id")
            await pool.execute('INSERT INTO account_sources VALUES($1,$2),($3,$2)',account,source,second)
            now=datetime.now(timezone.utc)
            msg=SimpleNamespace(id=100,peer_id=types.PeerChannel(999999),message='SL1',entities=[],media=None,date=now,edit_date=None,grouped_id=None)
            store=PostgresCaptureStore(pool,-999)
            await store.capture('edit_revision_case',-1000000999999,msg,advance=True)
            mid=await pool.fetchval('SELECT id FROM messages WHERE source_id=$1',source)
            msg.message='SL2';msg.edit_date=now+timedelta(seconds=1)
            results=await asyncio.gather(store.edit('edit_revision_case',-1000000999999,msg),store.edit('edit_revision_second',-1000000999999,msg))
            assert sorted(results)==[False,True]
            assert not await store.edit('edit_revision_case',-1000000999999,msg)
            assert await pool.fetchval('SELECT count(*) FROM edit_jobs WHERE message_id=$1',mid)==0
            await pool.execute("UPDATE deliveries SET status='delivered',destination_message_ids=ARRAY[55]::bigint[],destination_message_id=55 WHERE message_id=$1",mid)
            msg.message='SL3';msg.edit_date=now+timedelta(seconds=2)
            assert await store.edit('edit_revision_case',-1000000999999,msg)
            msg.message='stale';msg.edit_date=now+timedelta(seconds=1)
            assert not await store.edit('edit_revision_case',-1000000999999,msg)
            msg.message='SL4';msg.edit_date=now+timedelta(seconds=3)
            assert await store.edit('edit_revision_case',-1000000999999,msg)
            assert await pool.fetchval('SELECT text FROM messages WHERE id=$1',mid)=='SL4'
            transport=SimpleNamespace(send=AsyncMock(return_value={'destination_message_ids':[155],'sender_type':'bot','sender_id':42,'correction_reason':'Edited reply to original signal'}))
            assert await process_edit(pool,transport,AsyncMock(return_value=True))
            assert transport.send.call_args.args[0]['revision']==4
            assert await pool.fetchval('SELECT synced_revision FROM deliveries WHERE message_id=$1',mid)==4
            original=await pool.fetchrow('SELECT original_destination_message_ids,original_sender_type,destination_message_ids FROM deliveries WHERE message_id=$1',mid)
            assert list(original['original_destination_message_ids'])==[55] and original['original_sender_type']=='legacy_unknown'
            assert list(original['destination_message_ids'])==[155]
            assert await pool.fetchval("SELECT count(*) FROM edit_jobs WHERE message_id=$1 AND status='superseded'",mid)==1
            # Real original-send guard holds the revision stable until receipt commit.
            from signalflex.outbox import PostgresDeliveryStore
            guard=PostgresDeliveryStore(pool)
            await pool.execute("UPDATE deliveries SET status='sending' WHERE message_id=$1",mid)
            async with guard.delivery_guard({'message_id':mid}):
                msg.message='SL5';msg.edit_date=now+timedelta(seconds=4)
                revision_task=asyncio.create_task(store.edit('edit_revision_case',-1000000999999,msg))
                await asyncio.sleep(.05)
                assert not revision_task.done()
                assert await pool.fetchval('SELECT revision FROM messages WHERE id=$1',mid)==4
                await pool.execute("UPDATE deliveries SET status='delivered' WHERE message_id=$1",mid)
            assert await asyncio.wait_for(revision_task,2)
            assert await pool.fetchval("SELECT count(*) FROM edit_jobs WHERE message_id=$1 AND revision=5 AND status='pending'",mid)==1
            from signalflex.bot_delivery import retry_bot
            blocked=SimpleNamespace(send=AsyncMock(side_effect=retry_bot('Bot credentials or destination permission unavailable')))
            # Known unavailable bot remains queued even above normal retry budget.
            await pool.execute("UPDATE edit_jobs SET attempt_count=99 WHERE message_id=$1 AND revision=5",mid)
            for _ in range(2):
                assert await process_edit(pool,blocked,AsyncMock(return_value=True))
                await pool.execute("UPDATE edit_jobs SET next_attempt_at=now() WHERE message_id=$1 AND revision=5",mid)
            did=await pool.fetchval('SELECT id FROM deliveries WHERE message_id=$1',mid)
            assert await pool.fetchval("SELECT status FROM edit_jobs WHERE message_id=$1 AND revision=5",mid)=='pending'
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='bot_unavailable' AND details->>'delivery_id'=$1 AND resolved_at IS NULL",str(did))==1
            transport.send.return_value['destination_message_ids']=[255]
            assert await process_edit(pool,transport,AsyncMock(return_value=True))
            original=await pool.fetchrow('SELECT original_destination_message_ids,original_sender_type,destination_message_ids FROM deliveries WHERE message_id=$1',mid)
            assert list(original['original_destination_message_ids'])==[55] and original['original_sender_type']=='legacy_unknown'
            assert list(original['destination_message_ids'])==[255]
            receipts=await pool.fetch("SELECT destination_message_ids FROM edit_jobs WHERE message_id=$1 AND status='synced' ORDER BY revision",mid)
            assert [list(r['destination_message_ids']) for r in receipts]==[[155],[255]]
            assert await pool.fetchval("SELECT count(*) FROM alerts WHERE kind='bot_unavailable' AND details->>'delivery_id'=$1 AND resolved_at IS NOT NULL",str(did))==1
            await pool.execute("DELETE FROM alerts WHERE details->>'delivery_id'=$1",str(did))
            # Deterministic capture/edit inversion regression: the edit owns the
            # advisory lock before duplicate capture reaches revision handling.
            import signalflex.store as store_module
            from signalflex.revisions import record_revision
            entered=asyncio.Event()
            async def observed_revision(*args,**kwargs):
                entered.set()
                return await record_revision(*args,**kwargs)
            monkeypatch.setattr(store_module,'record_revision',observed_revision)
            duplicate=SimpleNamespace(**vars(msg))
            duplicate.message='older capture';duplicate.edit_date=now+timedelta(seconds=2)
            async with pool.acquire() as editor:
                async with editor.transaction():
                    await editor.execute('SELECT pg_advisory_xact_lock($1::bigint)',-mid)
                    task=asyncio.create_task(store.capture('edit_revision_case',-1000000999999,duplicate))
                    await asyncio.wait_for(entered.wait(),2)
                    await editor.execute("SET LOCAL lock_timeout='500ms'")
                    # Old ON CONFLICT DO UPDATE held this row and deadlocked.
                    await editor.fetchrow('SELECT id FROM messages WHERE id=$1 FOR UPDATE',mid)
                    await record_revision(editor,mid,'SL6','[]',None,now+timedelta(seconds=6))
            await asyncio.wait_for(task,2)
            assert await pool.fetchval('SELECT text FROM messages WHERE id=$1',mid)=='SL6'
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE source_id=$1',source)==1

        finally:
            if 'mid' in locals():
                await pool.execute('DELETE FROM edit_jobs WHERE message_id=$1',mid)
                await pool.execute('DELETE FROM message_revisions WHERE message_id=$1',mid)
                await pool.execute('DELETE FROM deliveries WHERE message_id=$1',mid)
                await pool.execute('DELETE FROM messages WHERE id=$1',mid)
            if 'source' in locals():
                await pool.execute('DELETE FROM checkpoints WHERE source_id=$1',source)
                await pool.execute('DELETE FROM account_sources WHERE source_id=$1',source)
                await pool.execute('DELETE FROM sources WHERE id=$1',source)
            if 'account' in locals():await pool.execute('DELETE FROM accounts WHERE id=$1',account)
            if 'second' in locals():await pool.execute('DELETE FROM accounts WHERE id=$1',second)
            await pool.close()
    asyncio.run(run())


def test_album_event_and_reconciliation_share_member_fetch_lock():
    async def scenario():
        peer=-1000000000001
        started=asyncio.Event();release=asyncio.Event();second_started=asyncio.Event()
        old=SimpleNamespace(id=5,peer_id=types.PeerChannel(1),grouped_id=700,message='old')
        latest=SimpleNamespace(id=5,peer_id=types.PeerChannel(1),grouped_id=700,message='latest')
        async def first_fetch(*args,**kwargs):
            started.set();await release.wait();return old
        async def second_fetch(*args,ids=None,**kwargs):
            # The batch probe finds the edit; the re-fetch must wait for the lock.
            if isinstance(ids,list):return [SimpleNamespace(id=5,edit_date=1)]
            second_started.set();return latest
        writes=[]
        async def edited(account,selected,message):writes.append(message.message)
        store=SimpleNamespace(edit=edited,edit_candidates=AsyncMock(return_value=[{'id':1,'telegram_message_id':5,'media_reference':'{"kind":"album","members":[{"message_id":5}]}'}]))
        event_collector=Collector(SimpleNamespace(get_messages=first_fetch),'first',{peer},store,lambda p:None)
        scan_collector=Collector(SimpleNamespace(get_messages=second_fetch),'second',{peer},store,lambda p:None)
        event=asyncio.create_task(event_collector.on_edit(SimpleNamespace(chat_id=peer,message=old)))
        await started.wait()
        scan=asyncio.create_task(scan_collector.reconcile_edits(peer))
        await asyncio.sleep(0)
        assert not second_started.is_set()
        release.set()
        await asyncio.gather(event,scan)
        assert writes==['old','latest']
    asyncio.run(scenario())


def test_album_revision_hash_ignores_observation_timestamp():
    before={'kind':'album','members':[{'message_id':1,'text':'TP1','reference':'{"id":"99","kind":"photo"}'}]}
    after={'kind':'album','members':[{'message_id':1,'text':'TP1','reference':'{"kind":"photo","id":"99"}','source_edited_at':None}]}
    import json
    assert content_hash('TP1',[],json.dumps(before))==content_hash('TP1',[],json.dumps(after))
    after['members'][0]['text']='TP2'
    assert content_hash('TP1',[],json.dumps(before))!=content_hash('TP1',[],json.dumps(after))


def test_reconcile_timeout_retains_completed_page_progress():
    async def scenario():
        peer=-1000000000001
        rows=[{'id':30,'telegram_message_id':3,'media_reference':None}, {'id':20,'telegram_message_id':2,'media_reference':None}]
        store=SimpleNamespace(edit_candidates=AsyncMock(return_value=rows))
        async def probe(selected,ids):return [SimpleNamespace(id=i,edit_date=1) for i in ids]
        collector=Collector(SimpleNamespace(get_messages=probe),'a',{peer},store,lambda p:None)
        async def refresh(selected,mid):
            if mid==2:raise asyncio.CancelledError()
        collector.refresh_edit=refresh
        with pytest.raises(asyncio.CancelledError):await collector.reconcile_edits(peer)
        assert collector.edit_cursor[peer]==30
        store.edit_candidates.return_value=[]
        await collector.reconcile_edits(peer)
        assert store.edit_candidates.call_args.args[-1]==30
    asyncio.run(scenario())
