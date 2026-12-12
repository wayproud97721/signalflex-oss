"""Owner disposition preserves deduplication and receipts; never queues a resend."""
import json
import os
import uuid
import pytest
from fastapi.testclient import TestClient
from signalflex.api import app
from test_zz_delivery_queue_cleanup import headers

pytestmark = pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')


def test_skip_uncertain_preserves_evidence_and_resolves_only_matching_alert(headers):
    owner = headers('development@gmail.com')
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.get('/api/session', headers=owner).status_code == 200
        pool = app.state.pool
        query = lambda sql, *args: c.portal.call(pool.fetchval, sql, *args)
        base = uuid.uuid4().int % 10**12
        source = query("INSERT INTO sources(telegram_peer_id,title) VALUES($1,'skip fixture') RETURNING id", -base)
        delivery_ids = []
        message_ids = []
        alert_ids = []
        try:
            for i, status in enumerate(['uncertain','pending','sending','delivered','failed','incomplete','skipped']):
                mid = query("INSERT INTO messages(source_id,telegram_message_id,posted_at) VALUES($1,$2,now()) RETURNING id", source, base+i)
                message_ids.append(mid)
                did = query("INSERT INTO deliveries(message_id,destination_peer_id,status,attempt_count,destination_message_ids,last_error) VALUES($1,-1001,$2,1,ARRAY[901]::bigint[],'original failure') RETURNING id", mid, status)
                delivery_ids.append(did)
                aid = query("INSERT INTO alerts(kind,details) VALUES('delivery_uncertain',jsonb_build_object('delivery_id',$1::bigint)) RETURNING id", did)
                alert_ids.append(aid)
            target = delivery_ids[0]
            path = f'/api/deliveries/{target}/skip'
            body = {'confirm': True, 'reason': 'Owner retires old promotion; do not resend'}
            assert c.post(path, json=body).status_code in (401,403)
            assert c.post(path, headers=headers('unknown@example.com'), json=body).status_code == 403
            for bad in ({'reason':'valid reason'}, {'confirm':False,'reason':'valid reason'}, {'confirm':True,'reason':'     '}):
                assert c.post(path, headers=owner, json=bad).status_code == 422
            for did in delivery_ids[1:]+[base+10**13]:
                assert c.post(f'/api/deliveries/{did}/skip', headers=owner, json=body).status_code == 409
            result = c.post(path, headers=owner, json=body)
            assert result.status_code == 200, result.text
            assert result.json() == {'id':target,'status':'skipped','resent':False}
            assert c.post(path, headers=owner, json=body).status_code == 409
            assert query('SELECT status FROM deliveries WHERE id=$1',target) == 'skipped'
            assert query('SELECT destination_message_ids FROM deliveries WHERE id=$1',target) == [901]
            assert query('SELECT delivered_at FROM deliveries WHERE id=$1',target) is None
            assert query('SELECT attempt_count FROM deliveries WHERE id=$1',target) == 1
            assert query('SELECT count(*) FROM messages WHERE id=$1',message_ids[0]) == 1
            assert query('SELECT resolved_at IS NOT NULL FROM alerts WHERE id=$1',alert_ids[0])
            assert not query('SELECT resolved_at IS NOT NULL FROM alerts WHERE id=$1',alert_ids[1])
            events = c.portal.call(pool.fetch,"SELECT actor,action FROM audit_events WHERE action LIKE 'skip_uncertain_delivery:%'")
            matching = [r for r in events if json.loads(r['action'].split(':',1)[1])['delivery_id']==target]
            assert len(matching)==1 and matching[0]['actor']=='development@gmail.com'
            evidence=json.loads(matching[0]['action'].split(':',1)[1])
            assert evidence['previous_error']=='original failure' and evidence['receipt_ids']==[901]
            assert c.post(f'/api/deliveries/{target}/retry',headers=owner).status_code==409
            assert c.post(f'/api/deliveries/{target}/reconcile',headers=owner,json={'destination_message_ids':[901],'reason':'test evidence'}).status_code==409
        finally:
            async def cleanup():
                await pool.execute('DELETE FROM alerts WHERE id=ANY($1::bigint[])',alert_ids)
                await pool.execute('DELETE FROM deliveries WHERE id=ANY($1::bigint[])',delivery_ids)
                await pool.execute('DELETE FROM messages WHERE id=ANY($1::bigint[])',message_ids)
                await pool.execute('DELETE FROM sources WHERE id=$1',source)
            c.portal.call(cleanup)
