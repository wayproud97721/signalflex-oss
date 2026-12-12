import json
import os
import uuid
import pytest
from test_z_api_privacy import workspace
from signalflex.api import app
from signalflex.secrets import encrypt
pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')


def test_restore_retired_delivery_requires_original_verified_route(workspace):
    c,owner,people,accounts=workspace
    async def seed():
        pool=app.state.pool
        sid=await pool.fetchval('INSERT INTO sources(title,telegram_peer_id) VALUES($1,$2) RETURNING id',uuid.uuid4().hex,-int(uuid.uuid4().int%10**12+1))
        mid=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,text,captured_by_account_id,media_reference) VALUES($1,1,now(),'preserved',$2,'legacy-invalid-json') RETURNING id",sid,accounts['owner'])
        did=await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,status,last_error) VALUES($1,-987654,'failed','Configuration changed; automatic replay prohibited') RETURNING id",mid)
        for key,value in [('enabled','false'),('destination','-987654'),('delivery_bot',encrypt(json.dumps({'id':42,'token':'test'}))),('delivery_bot_destination_verified',json.dumps({'bot_id':42,'peer_id':-987654}))]:
            await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value',key,value)
        return did,mid
    did,mid=c.portal.call(seed)
    url=f'/api/deliveries/{did}/restore-route'
    def restore(headers=owner):return c.post(url,headers=headers,json={'confirm':True})
    assert restore(people['member'][0]).status_code==403
    async def setting(key,value):await app.state.pool.execute('UPDATE app_settings SET value=$2 WHERE key=$1',key,value)
    c.portal.call(setting,'enabled','true');assert restore().status_code==409
    c.portal.call(setting,'enabled','false')
    c.portal.call(setting,'destination','-123');assert restore().status_code==409
    c.portal.call(setting,'destination','-987654')
    async def receipts(ids):await app.state.pool.execute('UPDATE deliveries SET destination_message_ids=$2 WHERE id=$1',did,ids)
    c.portal.call(receipts,[7]);assert restore().status_code==409
    c.portal.call(receipts,[])
    assert c.post(url,headers=owner,json={'confirm':False}).status_code==422
    assert restore().status_code==200
    assert restore().status_code==409
    async def verify():
        row=await app.state.pool.fetchrow('SELECT * FROM deliveries WHERE id=$1',did)
        assert row['destination_peer_id']==-987654 and row['message_id']==mid and row['attempt_count']==0 and row['last_error'] is None
        assert await app.state.pool.fetchval('SELECT text FROM messages WHERE id=$1',mid)=='preserved'
        assert await app.state.pool.fetchval('SELECT actor FROM audit_events WHERE action=$1',f'delivery_route_restored:{did}')=='development@gmail.com'
    c.portal.call(verify)
    response=c.get('/api/history?media_kind=unsupported',headers=owner)
    assert response.status_code==200 and any(x['id']==mid and x['media_kind']=='unsupported' for x in response.json())
    assert c.get('/api/history?media_kind=invalid',headers=owner).status_code==422
    assert c.get('/api/deliveries',headers=owner).status_code==200

    # Ordinary retry can run with forwarding active, but never bypasses route
    # binding or receipt quarantine, including incomplete media deliveries.
    async def status(value,error=None):
        await app.state.pool.execute('UPDATE deliveries SET status=$2,last_error=$3 WHERE id=$1',did,value,error)
    retry=f'/api/deliveries/{did}/retry'
    c.portal.call(status,'incomplete')
    assert c.post(retry,headers=people['member'][0]).status_code==403
    c.portal.call(setting,'destination','-123')
    assert c.post(retry,headers=owner).status_code==409
    c.portal.call(setting,'destination','-987654')
    c.portal.call(receipts,[123]);assert c.post(retry,headers=owner).status_code==409
    c.portal.call(receipts,[])
    for state in ('uncertain','delivered'):
        c.portal.call(status,state);assert c.post(retry,headers=owner).status_code==409
    c.portal.call(status,'failed','Configuration changed; automatic replay prohibited')
    assert c.post(retry,headers=owner).status_code==409
    c.portal.call(setting,'enabled','true')
    for state in ('incomplete','failed'):
        c.portal.call(status,state)
        assert c.post(retry,headers=owner).status_code==200
        assert c.post(retry,headers=owner).status_code==409
    async def retry_audit():
        assert await app.state.pool.fetchval("SELECT count(*) FROM audit_events WHERE action=$1 AND actor='development@gmail.com'",f'retry_delivery:{did}')==2
    c.portal.call(retry_audit)


def test_fresh_start_blocks_retry_and_route_restore_without_deleting_history(workspace):
    c,owner,people,accounts=workspace
    async def seed():
        pool=app.state.pool
        sid=await pool.fetchval("INSERT INTO sources(title,telegram_peer_id,start_after_message_id,start_after_at) VALUES($1,$2,10,now()) RETURNING id",uuid.uuid4().hex,-int(uuid.uuid4().int%10**12+1))
        mid=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,text,captured_by_account_id) VALUES($1,5,now()-interval '1 day','history preserved',$2) RETURNING id",sid,accounts['owner'])
        did=await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,status,last_error) VALUES($1,-987654,'failed','Fresh start; automatic replay prohibited') RETURNING id",mid)
        for key,value in [('enabled','false'),('destination','-987654'),('delivery_bot',encrypt(json.dumps({'id':42,'token':'test'}))),('delivery_bot_destination_verified',json.dumps({'bot_id':42,'peer_id':-987654}))]:
            await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value',key,value)
        return did,mid
    did,mid=c.portal.call(seed)
    for error in ('Fresh start; automatic replay prohibited','Configuration changed; automatic replay prohibited',None):
        async def change():await app.state.pool.execute('UPDATE deliveries SET last_error=$2 WHERE id=$1',did,error)
        c.portal.call(change)
        assert c.post(f'/api/deliveries/{did}/retry',headers=owner).status_code==409
        assert c.post(f'/api/deliveries/{did}/restore-route',headers=owner,json={'confirm':True}).status_code==409
    async def verify():
        assert await app.state.pool.fetchval('SELECT status FROM deliveries WHERE id=$1',did)=='failed'
        assert await app.state.pool.fetchval('SELECT text FROM messages WHERE id=$1',mid)=='history preserved'
    c.portal.call(verify)
