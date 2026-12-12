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
    monkeypatch.setenv('CF_ACCESS_ISSUER','https://queue.cloudflareaccess.com')
    monkeypatch.setenv('CF_ACCESS_AUD','queue-test')
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    monkeypatch.setattr(auth,'keys',lambda issuer:SimpleNamespace(get_signing_key_from_jwt=lambda token:SimpleNamespace(key=key.public_key())))
    def make(email):
        now=datetime.now(timezone.utc)
        return {'cf-access-jwt-assertion':jwt.encode({'iss':'https://queue.cloudflareaccess.com','aud':'queue-test','sub':email,
            'email':email,'iat':now,'exp':now+timedelta(minutes=5)},key,algorithm='RS256')}
    return make


def test_queue_cleanup_deletes_finished_items_and_keeps_open_work(headers):
    owner=headers('development@gmail.com')
    with TestClient(app,raise_server_exceptions=False) as c:
        pool=app.state.pool
        fetch=lambda sql,*a:c.portal.call(pool.fetchval,sql,*a)
        assert c.get('/api/session',headers=owner).status_code==200
        base=uuid.uuid4().int%10**9
        async def seed():
            source=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-100777000222,'queue_cleanup_src') ON CONFLICT(telegram_peer_id) DO UPDATE SET title=EXCLUDED.title RETURNING id")
            ids={}
            for n,(name,status,age) in enumerate([('sent','delivered','3 days'),('failed','failed','3 days'),('incomplete','incomplete','3 days'),
                    ('skipped','skipped','3 days'),('pending','pending','3 days'),('uncertain','uncertain','3 days'),('fresh','failed','1 hour'),('old_sent','delivered','10 days')]):
                ids[name]=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at) VALUES($1,$2,now(),now()-$3::text::interval) RETURNING id",source,base+n,age)
                await pool.execute("INSERT INTO deliveries(message_id,destination_peer_id,status) VALUES($1,-1001,$2)",ids[name],status)
            await pool.execute("UPDATE deliveries SET next_attempt_at=now()-interval '2 hours' WHERE message_id=$1",ids['pending'])
            return ids
        ids=c.portal.call(seed)
        alive=lambda name:fetch('SELECT count(*) FROM messages WHERE id=$1',ids[name])==1
        s=c.get('/api/deliveries/cleanup-summary',headers=owner).json()
        assert s['removable']['failed']>=2 and s['kept']['uncertain']>=1 and s['kept']['stuck']>=1
        assert c.post('/api/deliveries/cleanup',headers=owner,json={'kinds':[]}).status_code==422
        assert c.post('/api/deliveries/cleanup',headers=owner,json={'kinds':['failed'],'older_than_days':-1}).status_code==422
        # Only items older than 7 days first.
        r=c.post('/api/deliveries/cleanup',headers=owner,json={'kinds':['delivered'],'older_than_days':7})
        assert r.status_code==200,r.text
        assert not alive('old_sent') and alive('sent')
        r=c.post('/api/deliveries/cleanup',headers=owner,json={'kinds':['failed','skipped']})
        assert r.status_code==200 and r.json()['removed']>=3
        assert not alive('failed') and not alive('incomplete') and not alive('skipped') and alive('sent')
        assert fetch('SELECT count(*) FROM deliveries WHERE message_id=$1',ids['failed'])==0
        # In-flight, uncertain and last-24-hour items always stay.
        assert alive('pending') and alive('uncertain') and alive('fresh')
        assert fetch("SELECT count(*) FROM audit_events WHERE action LIKE 'delivery_queue_cleanup:%'")>=2
        # Including today: a 1-hour-old failed item goes only once every checkpoint is past it.
        async def checkpoint(last):
            src=await pool.fetchval('SELECT source_id FROM messages WHERE id=$1',ids['fresh'])
            acc=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES('queue_cleanup_acc','x') ON CONFLICT(label) DO UPDATE SET label=EXCLUDED.label RETURNING id")
            await pool.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2) ON CONFLICT DO NOTHING',acc,src)
            await pool.execute('INSERT INTO checkpoints(account_id,source_id,last_message_id) VALUES($1,$2,$3) ON CONFLICT(account_id,source_id) DO UPDATE SET last_message_id=EXCLUDED.last_message_id',acc,src,last)
            return acc
        acc=c.portal.call(checkpoint,base)
        r=c.post('/api/deliveries/cleanup',headers=owner,json={'kinds':['failed'],'older_than_days':0})
        assert r.status_code==200 and alive('fresh') and alive('pending')
        c.portal.call(checkpoint,base+100)
        r=c.post('/api/deliveries/cleanup',headers=owner,json={'kinds':['failed'],'older_than_days':0})
        assert r.status_code==200 and not alive('fresh') and alive('pending') and alive('uncertain')
        async def undo():
            await pool.execute('DELETE FROM checkpoints WHERE account_id=$1',acc)
            await pool.execute('DELETE FROM account_sources WHERE account_id=$1',acc)
            await pool.execute('DELETE FROM accounts WHERE id=$1',acc)
        c.portal.call(undo)
        async def cleanup():
            await pool.execute('DELETE FROM deliveries WHERE message_id = ANY($1::bigint[])',list(ids.values()))
            await pool.execute('DELETE FROM messages WHERE id = ANY($1::bigint[])',list(ids.values()))
        c.portal.call(cleanup)
