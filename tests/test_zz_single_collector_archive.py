import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
import pytest
from telethon import types
from test_z_api_privacy import workspace
from signalflex import onboarding

pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated migrated PostgreSQL required')


def channel_client(monkeypatch,peer):
    @asynccontextmanager
    async def client(*args):
        entity=types.Channel(id=abs(peer),title='Collector test',photo=types.ChatPhotoEmpty(),date=None,broadcast=True,noforwards=False)
        async def dialogs():return [SimpleNamespace(id=peer,entity=entity,is_channel=True,is_group=False)]
        yield SimpleNamespace(get_dialogs=dialogs)
    monkeypatch.setattr(onboarding,'account_client',client)


def collectors(c,sid):
    return sorted(r['account_id'] for r in c.portal.call(c.app.state.pool.fetch,'SELECT account_id FROM account_sources WHERE source_id=$1',sid))


def test_source_has_exactly_one_collector(workspace,monkeypatch):
    c,owner,people,accounts=workspace
    first=accounts['owner']
    second=c.post('/api/accounts',headers=owner,json={'label':'second_'+uuid.uuid4().hex[:8]}).json()['id']
    peer=-int(uuid.uuid4().hex[:10],16)
    channel_client(monkeypatch,peer)
    sid=c.post('/api/sources',headers=owner,json={'title':'Collector test','peer_id':str(peer),'account_id':first}).json()['id']
    assert collectors(c,sid)==[first]
    # Re-adding the same channel from another account keeps the original collector.
    assert c.post('/api/sources',headers=owner,json={'title':'Collector test','peer_id':str(peer),'account_id':second}).status_code==201
    assert collectors(c,sid)==[first]
    # Assigning a second account without replace is refused instead of collecting twice.
    refused=c.put(f'/api/accounts/{second}/sources/{sid}',headers=owner)
    assert refused.status_code==409 and 'Already collected' in refused.json()['detail']
    assert collectors(c,sid)==[first]
    moved=c.put(f'/api/accounts/{second}/sources/{sid}?replace=true',headers=owner)
    assert moved.status_code==200,moved.text
    assert collectors(c,sid)==[second]
    # Same account again is idempotent.
    assert c.put(f'/api/accounts/{second}/sources/{sid}',headers=owner).status_code==200
    assert collectors(c,sid)==[second]


def test_archive_lists_restores_and_purges_with_confirmation(workspace,monkeypatch):
    c,owner,people,accounts=workspace
    account=accounts['owner']
    peer=-int(uuid.uuid4().hex[:10],16)
    channel_client(monkeypatch,peer)
    sid=c.post('/api/sources',headers=owner,json={'title':'Archive test','peer_id':str(peer),'account_id':account}).json()['id']
    async def history():
        pool=c.app.state.pool
        mid=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_by_account_id) VALUES($1,1,now(),$2) RETURNING id",sid,account)
        await pool.execute("INSERT INTO message_revisions(message_id,revision,text,entities_json,content_hash) VALUES($1,1,'x','[]','h')",mid)
        did=await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,status) VALUES($1,-100,'delivered') RETURNING id",mid)
        await pool.execute('INSERT INTO edit_jobs(delivery_id,message_id,revision) VALUES($1,$2,1)',did,mid)
        await pool.execute('INSERT INTO checkpoints(account_id,source_id,last_message_id) VALUES($1,$2,1)',account,sid)
    c.portal.call(history)
    assert c.delete(f'/api/sources/{sid}',headers=owner).status_code==200
    assert sid not in [s['id'] for s in c.get('/api/sources',headers=owner).json()]
    archived=c.get('/api/archive',headers=owner)
    assert archived.status_code==200
    entry=next(s for s in archived.json()['sources'] if s['id']==sid)
    assert entry['stored_messages']==1
    # Non-owners cannot see or change the archive.
    for headers,_ in people.values():
        assert c.get('/api/archive',headers=headers).status_code==403
        assert c.post(f'/api/archive/sources/{sid}/purge',headers=headers,json={'confirm':True}).status_code==403
    # Restore brings it back paused, without a collector.
    assert c.post(f'/api/archive/sources/{sid}/restore',headers=owner).status_code==200
    restored=next(s for s in c.get('/api/sources',headers=owner).json() if s['id']==sid)
    assert restored['enabled'] is False
    assert collectors(c,sid)==[]
    # Active items cannot be purged; confirmation is mandatory.
    assert c.post(f'/api/archive/sources/{sid}/purge',headers=owner,json={'confirm':True}).status_code==404
    assert c.delete(f'/api/sources/{sid}',headers=owner).status_code==200
    assert c.post(f'/api/archive/sources/{sid}/purge',headers=owner,json={}).status_code==422
    purged=c.post(f'/api/archive/sources/{sid}/purge',headers=owner,json={'confirm':True})
    assert purged.status_code==200,purged.text
    left=c.portal.call(c.app.state.pool.fetchval,'SELECT count(*) FROM messages WHERE source_id=$1',sid)
    assert left==0
    assert sid not in [s['id'] for s in c.get('/api/archive',headers=owner).json()['sources']]


def test_account_purge_keeps_messages_and_never_touches_live_sessions(workspace,monkeypatch):
    c,owner,people,accounts=workspace
    aid=c.post('/api/accounts',headers=owner,json={'label':'purge_'+uuid.uuid4().hex[:8]}).json()['id']
    sid=c.portal.call(c.app.state.pool.fetchval,"INSERT INTO sources(telegram_peer_id,title) VALUES($1,'Kept source') RETURNING id",-int(uuid.uuid4().hex[:10],16))
    mid=c.portal.call(c.app.state.pool.fetchval,"INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_by_account_id) VALUES($1,1,now(),$2) RETURNING id",sid,aid)
    # A live account cannot be purged.
    assert c.post(f'/api/archive/accounts/{aid}/purge',headers=owner,json={'confirm':True}).status_code==404
    assert c.delete(f'/api/accounts/{aid}',headers=owner).status_code==200
    assert any(a['id']==aid for a in c.get('/api/archive',headers=owner).json()['accounts'])
    # A stray session row blocks the purge rather than being deleted.
    c.portal.call(c.app.state.pool.execute,"INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id) VALUES($1,'x',$2)",aid,int(uuid.uuid4().hex[:12],16))
    assert c.post(f'/api/archive/accounts/{aid}/purge',headers=owner,json={'confirm':True}).status_code==409
    c.portal.call(c.app.state.pool.execute,'DELETE FROM account_sessions WHERE account_id=$1',aid)
    assert c.post(f'/api/archive/accounts/{aid}/purge',headers=owner,json={'confirm':True}).status_code==200
    row=c.portal.call(c.app.state.pool.fetchrow,'SELECT captured_by_account_id FROM messages WHERE id=$1',mid)
    assert row is not None and row['captured_by_account_id'] is None


def test_configuration_changes_apply_live_while_forwarding_enabled(workspace,monkeypatch):
    c,owner,people,accounts=workspace
    first=accounts['owner']
    second=c.post('/api/accounts',headers=owner,json={'label':'live_'+uuid.uuid4().hex[:8]}).json()['id']
    peer=-int(uuid.uuid4().hex[:10],16)
    channel_client(monkeypatch,peer)
    applied=[]
    async def apply():applied.append(True)
    monkeypatch.setattr(c.app.state.runtime,'apply_configuration',apply,raising=False)
    sid=c.post('/api/sources',headers=owner,json={'title':'Live test','peer_id':str(peer),'account_id':first}).json()['id']
    c.portal.call(c.app.state.pool.execute,"INSERT INTO app_settings(key,value) VALUES('enabled','true') ON CONFLICT(key) DO UPDATE SET value='true'")
    try:
        applied.clear()
        assert c.put(f'/api/accounts/{second}/sources/{sid}?replace=true',headers=owner).status_code==200
        assert collectors(c,sid)==[second]
        assert c.patch(f'/api/sources/{sid}',headers=owner,json={'enabled':True}).status_code==200
        assert c.patch(f'/api/sources/{sid}',headers=owner,json={'title':'Live renamed'}).status_code==200
        assert c.delete(f'/api/sources/{sid}',headers=owner).status_code==200
        assert c.post(f'/api/archive/sources/{sid}/restore',headers=owner).status_code==200
        assert c.delete(f'/api/sources/{sid}',headers=owner).status_code==200
        # In-flight deliveries block a permanent delete instead of racing the sender.
        mid=c.portal.call(c.app.state.pool.fetchval,"INSERT INTO messages(source_id,telegram_message_id,posted_at) VALUES($1,1,now()) RETURNING id",sid)
        did=c.portal.call(c.app.state.pool.fetchval,"INSERT INTO deliveries(message_id,destination_peer_id,status) VALUES($1,-100,'sending') RETURNING id",mid)
        assert c.post(f'/api/archive/sources/{sid}/purge',headers=owner,json={'confirm':True}).status_code==409
        c.portal.call(c.app.state.pool.execute,"UPDATE deliveries SET status='delivered' WHERE id=$1",did)
        assert c.post(f'/api/archive/sources/{sid}/purge',headers=owner,json={'confirm':True}).status_code==200
        assert c.delete(f'/api/accounts/{second}',headers=owner).status_code==200
        assert c.post(f'/api/archive/accounts/{second}/purge',headers=owner,json={'confirm':True}).status_code==200
        assert len(applied)>=9
    finally:
        c.portal.call(c.app.state.pool.execute,"UPDATE app_settings SET value='false' WHERE key='enabled'")


def test_owner_test_reports_are_atomic_and_source_scoped(workspace, monkeypatch):
    import json
    from datetime import timedelta
    from fastapi import HTTPException
    from signalflex import management, daily_summary
    from signalflex.overview_metrics import report_metrics

    c, owner, people, accounts = workspace
    pool, run = c.app.state.pool, c.portal.call
    peer = -int(uuid.uuid4().hex[:11], 16)

    async def seed(account, symbol):
        sid = await pool.fetchval("""INSERT INTO sources(telegram_peer_id,title,archived_at,enabled)
            VALUES($1,'Sample channel',now(),false) RETURNING id""", -int(uuid.uuid4().hex[:11], 16))
        for i in (1, 2):
            mid = await pool.fetchval("""INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_by_account_id)
                VALUES($1,$2,now()-interval '5 seconds',$3) RETURNING id""", sid, i, account)
            did = await pool.fetchval("""INSERT INTO deliveries(message_id,destination_peer_id,status,delivered_at)
                VALUES($1,$2,'delivered',now()) RETURNING id""", mid, peer)
            await pool.execute("INSERT INTO message_revisions(message_id,revision,text,entities_json,content_hash) VALUES($1,1,'x','[]','h')", mid)
            await pool.execute('INSERT INTO edit_jobs(delivery_id,message_id,revision) VALUES($1,$2,1)', did, mid)
            await pool.execute("""INSERT INTO signal_ledger(origin,receipt_id,source_id,source_title,source_message_ids,
                destination_peer_id,delivered_at,kind,status,symbol,side,entry_price)
                VALUES('direct',$1,$2,'Sample channel',ARRAY[1],$3,now()-interval '2 hours','signal','open',$4,'BUY','123')""",
                did, sid, peer, symbol)
            job = await pool.fetchval("""INSERT INTO ai_jobs(source_id,origin,authorized_confirmed,source_label,
                input_sha256,status) VALUES($1,'restricted_source',true,'Sample channel','sample','rejected') RETURNING id""", sid)
            call = await pool.fetchval("""INSERT INTO ai_calls(connection_name,provider,model,ok,input_tokens,output_tokens,
                cost_usd,job_id) VALUES('sample','openrouter','fixture',true,110,12,0.002,$1) RETURNING id""", job)
            if i == 1:
                for table in ('edit_jobs', 'message_revisions', 'deliveries'):
                    await pool.execute(f'DELETE FROM {table} WHERE message_id=$1', mid)
                await pool.execute('DELETE FROM messages WHERE id=$1', mid)
                await pool.execute('DELETE FROM ai_jobs WHERE id=$1', job)
            else:
                await pool.execute('DELETE FROM ai_calls WHERE id=$1', call)
        return sid

    async def snapshot():
        async with pool.acquire() as conn:
            tx = conn.transaction()
            await tx.start()
            try:
                await conn.execute("DELETE FROM app_settings WHERE key='destination_thread_id'")
                await conn.execute("""INSERT INTO app_settings(key,value) VALUES('destination',$1)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value""", str(peer))
                today = await conn.fetchval("SELECT (now() AT TIME ZONE 'Asia/Dhaka')::date")
                periods = ('24h', '7d', '30d', 'all', 'custom')
                reports = [await report_metrics(conn, period, today-timedelta(days=2), today) for period in periods]
                return [(r['totals'], {s['source_id']: s for s in r['sources']}) for r in reports]
            finally:
                await tx.rollback()

    day = run(pool.fetchval, "SELECT ((now()-interval '2 hours') AT TIME ZONE 'Asia/Dhaka'+interval '1 minute')::date")

    def summary():
        return ' '.join(run(daily_summary.preview, pool, day, peer, None))

    sid = run(seed, accounts['owner'], 'XAUUSD')
    other = run(seed, accounts['member'], 'EURUSD')
    url = f'/api/archive/sources/{sid}/purge'
    counts = c.get(url+'-preview', headers=owner).json()
    assert counts == dict(source_id=sid, messages=2, deliveries=2, edits=2, ai_jobs=2, ai_calls=2, ledger=2)
    body = dict(confirm=True, typed_name='Sample channel', remove_test_reports=True, preview=counts)
    for headers, _ in people.values():
        assert c.get(url+'-preview', headers=headers).status_code == 403
        assert c.post(url, headers=headers, json=body).status_code == 403
    for change, status in [({'typed_name': 'wrong'}, 422), ({'preview': dict(counts, ledger=1)}, 409),
                           ({'preview': dict(counts, source_id=other)}, 409), ({'remove_test_reports': 'true'}, 422)]:
        assert c.post(url, headers=owner, json={**body, **change}).status_code == status
    before = run(snapshot)
    assert 'XAUUSD' in summary() and 'EURUSD' in summary()
    original = management.remove_test_metrics

    async def fail_after_delete(conn, counts):
        await original(conn, counts)
        raise HTTPException(409, 'Synthetic failure')

    with monkeypatch.context() as patch:
        patch.setattr(management, 'remove_test_metrics', fail_after_delete)
        assert c.post(url, headers=owner, json=body).status_code == 409
    assert c.get(url+'-preview', headers=owner).json() == counts
    assert run(snapshot) == before
    assert run(pool.fetchval, 'SELECT count(*) FROM messages WHERE source_id=$1', sid) == 1
    assert c.post(url, headers=owner, json=body).status_code == 200
    assert 'XAUUSD' not in summary() and 'EURUSD' in summary()
    audit = run(pool.fetchval, "SELECT action FROM audit_events WHERE action LIKE 'test_source_purged:%' ORDER BY id DESC LIMIT 1")
    assert json.loads(audit.split(':', 1)[1]) == counts
    after = run(snapshot)
    for (_, prev), (_, now) in zip(before, after):
        assert prev[sid]['signals'] == 2 and prev[sid]['tokens'] == 244
        assert prev[other]['calls'] == 2 and prev[other]['cost'] > 0
        assert now == {k: v for k, v in prev.items() if k != sid}
    # The normal delete retains the reports, including AI usage and daily summary.
    assert c.post(f'/api/archive/sources/{other}/purge', headers=owner, json={'confirm': True}).status_code == 200
    assert 'EURUSD' in summary()
    assert [r[0] for r in run(snapshot)] == [r[0] for r in after]
