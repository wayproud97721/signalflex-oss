import os
import uuid
import pytest
from test_z_api_privacy import workspace
from signalflex.api import app
from signalflex.secrets import encrypt
import json
pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')

def test_edit_metadata_scope_retry_and_uncertain_reconcile(workspace):
    c,owner,people,accounts=workspace
    jobs={}
    async def seed():
        pool=app.state.pool
        for role in ('owner','member'):
            source=await pool.fetchval('INSERT INTO sources(title,telegram_peer_id) VALUES($1,$2) RETURNING id','edit_'+uuid.uuid4().hex,-int(uuid.uuid4().int%10**12+1))
            mid=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,text,captured_by_account_id,revision) VALUES($1,1,now(),'secret_revision_content',$2,2) RETURNING id",source,accounts[role])
            await pool.execute("INSERT INTO message_revisions(message_id,revision,text,entities_json,content_hash) VALUES($1,2,'secret_revision_content','[]','hash')",mid)
            did=await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,status) VALUES($1,-9876,'delivered') RETURNING id",mid)
            jobs[role]=await pool.fetchval("INSERT INTO edit_jobs(delivery_id,message_id,revision,status) VALUES($1,$2,2,'failed') RETURNING id",did,mid)
        await pool.execute("INSERT INTO app_settings(key,value) VALUES('destination','-9876') ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value")
        await pool.execute("INSERT INTO app_settings(key,value) VALUES('delivery_bot',$1) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",encrypt(json.dumps({'id':42,'token':'test'})))
    c.portal.call(seed)
    member=people['member'][0]
    response=c.get('/api/edits',headers=member)
    assert response.status_code==200 and 'secret_revision_content' not in response.text
    assert jobs['member'] in [x['id'] for x in response.json()]
    assert jobs['owner'] not in [x['id'] for x in response.json()]
    assert c.post(f"/api/edits/{jobs['owner']}/retry",headers=member).status_code==403
    async def change_topic():
        await app.state.pool.execute("INSERT INTO app_settings(key,value) VALUES('destination_thread_id','77') ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value")
    c.portal.call(change_topic)
    assert c.post(f"/api/edits/{jobs['owner']}/retry",headers=owner).status_code==409
    async def restore_topic():
        await app.state.pool.execute("DELETE FROM app_settings WHERE key='destination_thread_id'")
    c.portal.call(restore_topic)
    assert c.post(f"/api/edits/{jobs['owner']}/retry",headers=owner).status_code==200
    assert c.post(f"/api/edits/{jobs['owner']}/retry",headers=owner).status_code==409
    async def uncertain():await app.state.pool.execute("UPDATE edit_jobs SET status='uncertain',expected_message_count=3,planned_sender_id=42,planned_destination_peer_id=-9876,operation='correction',destination_message_ids=ARRAY[90]::bigint[] WHERE id=$1",jobs['owner'])
    c.portal.call(uncertain)
    async def preserve_partial_receipts():
        from signalflex.edit_worker import mark_uncertain
        async with app.state.pool.acquire() as conn:
            job=await conn.fetchrow('SELECT * FROM edit_jobs WHERE id=$1',jobs['owner'])
            await mark_uncertain(conn,job,[90,91])
            await mark_uncertain(conn,job,[])
            assert list(await conn.fetchval('SELECT destination_message_ids FROM edit_jobs WHERE id=$1',jobs['owner']))==[90,91]
    c.portal.call(preserve_partial_receipts)
    body={'destination_message_ids':[90],'sender_id':42,'reason':'Owner inspected bot receipt'}
    assert c.post(f"/api/edits/{jobs['owner']}/reconcile",headers=member,json=body).status_code==403
    assert c.post(f"/api/edits/{jobs['owner']}/reconcile",headers=owner,json={**body,'sender_id':99}).status_code==409
    assert c.post(f"/api/edits/{jobs['owner']}/reconcile",headers=owner,json=body).status_code==409
    assert c.post(f"/api/edits/{jobs['owner']}/reconcile",headers=owner,json={**body,'destination_message_ids':[91,90,92]}).status_code==409
    body['destination_message_ids']=[90,91,92]
    async def mismatched_plan():
        await app.state.pool.execute('UPDATE edit_jobs SET planned_destination_thread_id=77 WHERE id=$1',jobs['owner'])
    c.portal.call(mismatched_plan)
    assert c.post(f"/api/edits/{jobs['owner']}/reconcile",headers=owner,json=body).status_code==409
    async def restore_plan():
        await app.state.pool.execute('UPDATE edit_jobs SET planned_destination_thread_id=NULL WHERE id=$1',jobs['owner'])
    c.portal.call(restore_plan)
    assert c.post(f"/api/edits/{jobs['owner']}/reconcile",headers=owner,json=body).status_code==200
    assert c.post(f"/api/edits/{jobs['owner']}/reconcile",headers=owner,json=body).status_code==409
