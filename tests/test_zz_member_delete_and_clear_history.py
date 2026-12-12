"""Permanent member delete and manual Clear history really remove database rows."""
import os
import uuid
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import pytest
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from signalflex import auth
from signalflex.api import app

pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')


@pytest.fixture
def headers(monkeypatch):
    monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
    monkeypatch.setenv('AUTH_MODE','cloudflare')
    monkeypatch.setenv('OWNER_EMAIL','development@gmail.com')
    monkeypatch.setenv('CF_ACCESS_ISSUER','https://clear.cloudflareaccess.com')
    monkeypatch.setenv('CF_ACCESS_AUD','clear-test')
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    monkeypatch.setattr(auth,'keys',lambda issuer:SimpleNamespace(get_signing_key_from_jwt=lambda token:SimpleNamespace(key=key.public_key())))
    def make(email):
        now=datetime.now(timezone.utc)
        return {'cf-access-jwt-assertion':jwt.encode({'iss':'https://clear.cloudflareaccess.com','aud':'clear-test','sub':email,
            'email':email,'iat':now,'exp':now+timedelta(minutes=5)},key,algorithm='RS256')}
    return make


def test_permanent_member_delete_removes_rows_and_archives_accounts(headers):
    owner=headers('development@gmail.com'); member=headers('gone@example.test')
    with TestClient(app,raise_server_exceptions=False) as c:
        fetch=lambda sql,*a:c.portal.call(app.state.pool.fetchval,sql,*a)
        assert c.get('/api/session',headers=owner).status_code==200
        token=c.post('/api/team/invites',headers=owner,json={'email':'gone@example.test','role':'member'}).json()['token']
        uid=c.post('/api/team/accept',headers=member,json={'token':token}).json()['principal']['id']
        account=c.post('/api/accounts',headers=member,json={'label':'gone_'+uuid.uuid4().hex[:8]}).json()['id']
        c.portal.call(app.state.pool.execute,"INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id) VALUES($1,'encrypted-placeholder',771234)",account)
        # Only the owner may delete, and the body must confirm.
        assert c.post(f'/api/team/users/{uid}/delete',headers=member,json={'confirm':True}).status_code==403
        assert c.post(f'/api/team/users/{uid}/delete',headers=owner,json={}).status_code==422
        owner_id=fetch("SELECT id FROM team_users WHERE role='owner'")
        assert c.post(f'/api/team/users/{owner_id}/delete',headers=owner,json={'confirm':True}).status_code==403
        deleted=c.post(f'/api/team/users/{uid}/delete',headers=owner,json={'confirm':True})
        assert deleted.status_code==200,deleted.text
        assert deleted.json()=={'deleted':True,'accounts_archived':1}
        assert fetch('SELECT count(*) FROM team_users WHERE id=$1',uid)==0
        assert fetch("SELECT count(*) FROM team_invites WHERE email='gone@example.test'")==0
        assert fetch('SELECT count(*) FROM account_sessions WHERE account_id=$1',account)==0
        assert fetch('SELECT owner_user_id FROM accounts WHERE id=$1',account)==owner_id
        assert fetch('SELECT archived_at IS NOT NULL AND NOT enabled FROM accounts WHERE id=$1',account) is True
        assert c.get('/api/session',headers=member).status_code==403
        assert all(u['id']!=uid for u in c.get('/api/team',headers=owner).json()['users'])
        assert any(a['id']==account for a in c.get('/api/archive',headers=owner).json()['accounts'])
        assert c.post(f'/api/team/users/{uid}/delete',headers=owner,json={'confirm':True}).status_code==404
        # The same email can be invited again as a brand-new member.
        again=c.post('/api/team/invites',headers=owner,json={'email':'gone@example.test'})
        assert again.status_code==201,again.text
        new_id=c.post('/api/team/accept',headers=member,json={'token':again.json()['token']}).json()['principal']['id']
        assert new_id!=uid
        assert c.post(f'/api/team/users/{new_id}/delete',headers=owner,json={'confirm':True}).status_code==200


def test_clear_history_deletes_chosen_history_and_keeps_open_work(headers):
    owner=headers('development@gmail.com')
    with TestClient(app,raise_server_exceptions=False) as c:
        pool=app.state.pool
        fetch=lambda sql,*a:c.portal.call(pool.fetchval,sql,*a)
        assert c.get('/api/session',headers=owner).status_code==200
        base=uuid.uuid4().int%10**9
        async def seed():
            source=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-100777000111,'clear_history_src') ON CONFLICT(telegram_peer_id) DO UPDATE SET title=EXCLUDED.title RETURNING id")
            done=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at) VALUES($1,$2,now(),now()-interval '2 days') RETURNING id",source,base)
            fresh=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at) VALUES($1,$2,now(),now()-interval '1 minute') RETURNING id",source,base+2)
            open_=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at) VALUES($1,$2,now(),now()-interval '1 minute') RETURNING id",source,base+1)
            await pool.execute("INSERT INTO deliveries(message_id,destination_peer_id,status) VALUES($1,-1001,'delivered'),($2,-1001,'pending'),($3,-1001,'delivered')",done,open_,fresh)
            await pool.execute("INSERT INTO audit_events(actor,action) VALUES('test','clear_history_seed')")
            await pool.execute("INSERT INTO alerts(kind,details,resolved_at) VALUES('clear_test','{}',now())")
            await pool.execute("INSERT INTO alerts(kind,details) VALUES('clear_test_open','{}')")
            await pool.execute("""INSERT INTO ai_jobs(authorized_confirmed,source_label,input_text,input_sha256,status) VALUES
                (true,'t','a','clear-a','delivered'),(true,'t','b','clear-b','needs_review')""")
            await pool.execute("INSERT INTO ai_calls(connection_name,provider,model,ok) VALUES('c','gemini','m',true)")
            return done,open_,fresh
        done,open_,fresh=c.portal.call(seed)
        summary=c.get('/api/history/summary',headers=owner).json()
        assert summary['activity']>=1 and summary['messages']>=1 and summary['ai']>=1
        assert summary['messages']==fetch("SELECT count(*) FROM messages WHERE captured_at<now()-interval '1 day'")
        assert c.post('/api/history/clear',headers=owner,json={}).status_code==422
        # Only the activity log first: messages stay.
        r=c.post('/api/history/clear',headers=owner,json={'activity':True})
        assert r.status_code==200,r.text
        assert fetch('SELECT count(*) FROM audit_events')==1
        assert fetch('SELECT action FROM audit_events')=='history_cleared:activity'
        assert fetch('SELECT count(*) FROM messages WHERE id=$1',done)==1
        r=c.post('/api/history/clear',headers=owner,json={'messages':True,'ai':True,'ai_costs':True,'alerts':True,'recovery':True})
        assert r.status_code==200,r.text
        assert r.json()['removed']['messages']>=1
        assert fetch('SELECT count(*) FROM messages WHERE id=$1',done)==0
        assert fetch('SELECT count(*) FROM deliveries WHERE message_id=$1',done)==0
        assert fetch('SELECT count(*) FROM messages WHERE id=$1',open_)==1
        # A finished message from the last 24 hours is never cleared by hand.
        assert fetch('SELECT count(*) FROM messages WHERE id=$1',fresh)==1
        assert fetch("SELECT count(*) FROM alerts WHERE kind='clear_test'")==0
        assert fetch("SELECT count(*) FROM alerts WHERE kind='clear_test_open'")==1
        assert fetch("SELECT count(*) FROM ai_jobs WHERE input_sha256='clear-a'")==0
        assert fetch("SELECT count(*) FROM ai_jobs WHERE input_sha256='clear-b'")==1
        assert fetch('SELECT count(*) FROM ai_calls')==0
        # Clean up the in-flight rows this test made.
        async def cleanup():
            await pool.execute('DELETE FROM deliveries WHERE message_id = ANY($1::bigint[])',[open_,fresh])
            await pool.execute('DELETE FROM messages WHERE id = ANY($1::bigint[])',[open_,fresh])
            await pool.execute("DELETE FROM alerts WHERE kind='clear_test_open'")
            await pool.execute("DELETE FROM ai_jobs WHERE input_sha256='clear-b'")
        c.portal.call(cleanup)


def test_cleared_message_is_never_captured_or_delivered_again(monkeypatch):
    """After Clear history removes an old delivered message, a later source edit
    of it is ignored and a recovery scan never fetches it again."""
    import asyncio
    import asyncpg
    from telethon.tl import types
    from signalflex.migrate import migrate
    from signalflex.store import PostgresCaptureStore
    from signalflex.retention import prune_messages
    from signalflex.history import MESSAGE_FLOOR_DAYS
    async def run():
        monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL']);await migrate()
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        suffix=uuid.uuid4().hex[:8];channel=900000000+uuid.uuid4().int%10**8;peer=-1000000000000-channel
        try:
            account=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref,enabled) VALUES($1,'X',true) RETURNING id",'clear_dup_'+suffix)
            source=await pool.fetchval("INSERT INTO sources(title,telegram_peer_id,enabled) VALUES('Clear dup',$1,true) RETURNING id",peer)
            await pool.execute('INSERT INTO account_sources VALUES($1,$2)',account,source)
            now=datetime.now(timezone.utc)
            store=PostgresCaptureStore(pool,-999)
            old=SimpleNamespace(id=500,peer_id=types.PeerChannel(channel),message='BUY 1',entities=[],media=None,date=now,edit_date=None,grouped_id=None)
            new=SimpleNamespace(id=501,peer_id=types.PeerChannel(channel),message='BUY 2',entities=[],media=None,date=now,edit_date=None,grouped_id=None)
            assert await store.capture('clear_dup_'+suffix,peer,old,advance=True)==1
            assert await store.capture('clear_dup_'+suffix,peer,new,advance=True)==1
            await pool.execute("UPDATE deliveries d SET status='delivered',destination_message_id=77 FROM messages m WHERE m.id=d.message_id AND m.source_id=$1",source)
            await pool.execute("UPDATE messages SET captured_at=now()-interval '2 days' WHERE source_id=$1 AND telegram_message_id=500",source)
            assert await prune_messages(pool,days=MESSAGE_FLOOR_DAYS)>=1
            assert await pool.fetchval('SELECT array_agg(telegram_message_id) FROM messages WHERE source_id=$1',source)==[501]
            # A source edit of the cleared message is ignored: nothing new is queued.
            old.message='BUY 1 edited';old.edit_date=now+timedelta(seconds=5)
            assert await store.edit('clear_dup_'+suffix,peer,old) is False
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE source_id=$1',source)==1
            assert await pool.fetchval("SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.source_id=$1 AND d.status<>'delivered'",source)==0
            assert await pool.fetchval('SELECT count(*) FROM edit_jobs j JOIN messages m ON m.id=j.message_id WHERE m.source_id=$1',source)==0
            # Recovery scans only fetch messages after the checkpoint, which is past the cleared one.
            assert await store.checkpoint('clear_dup_'+suffix,peer)>=501
        finally:
            await pool.execute('DELETE FROM deliveries WHERE message_id IN (SELECT id FROM messages WHERE source_id=$1)',source)
            await pool.execute('DELETE FROM message_revisions WHERE message_id IN (SELECT id FROM messages WHERE source_id=$1)',source)
            await pool.execute('DELETE FROM messages WHERE source_id=$1',source)
            await pool.execute('DELETE FROM checkpoints WHERE source_id=$1',source)
            await pool.execute('DELETE FROM account_sources WHERE source_id=$1',source)
            await pool.execute('DELETE FROM sources WHERE id=$1',source)
            await pool.execute('DELETE FROM accounts WHERE id=$1',account)
            await pool.close()
    asyncio.run(run())
