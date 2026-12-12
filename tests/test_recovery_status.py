import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from signalflex import management


def test_recovery_reports_runtime_measurements_without_invented_counts(monkeypatch):
    async def scenario():
        monkeypatch.setattr(management,'visible_account_ids',AsyncMock(return_value=[7]))
        pool=SimpleNamespace(fetch=AsyncMock(return_value=[{'label':'second','title':'Selected','source_peer':-123,'last_message_id':12,'updated_at':None,'error_type':'TimeoutError'}]))
        runtime=SimpleNamespace(scan_state={'second':{-123:{'phase':'error','completed':time.monotonic()-15,'retry_at':time.monotonic()+30}}})
        request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool,runtime=runtime)))
        result=await management.recovery(request)
        assert result[0]['scan_phase']=='error' and result[0]['last_recovery_at'] is not None
        assert 28<=result[0]['retry_after_seconds']<=30
        assert result[0]['recovered_count'] is None and result[0]['progress_known'] is False
        assert pool.fetch.call_args.args[-1]==[7]
    asyncio.run(scenario())

import os
import uuid
import pytest
from test_z_api_privacy import workspace
from signalflex.api import app

@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')
def test_recovery_events_remain_scoped_and_survive_empty_runtime(workspace):
    c,owner,people,accounts=workspace
    ids={}
    async def seed():
        for role in ('owner','member'):
            source=await app.state.pool.fetchval('INSERT INTO sources(title,telegram_peer_id) VALUES($1,$2) RETURNING id','recovery_'+uuid.uuid4().hex,-int(uuid.uuid4().int%10**12+1))
            await app.state.pool.execute('INSERT INTO checkpoints(account_id,source_id,last_message_id) VALUES($1,$2,12)',accounts[role],source)
            await app.state.pool.execute("INSERT INTO recovery_runs(account_id,source_id,phase,finished_at,checkpoint_before,checkpoint_after,error_type) VALUES($1,$2,'failed',now(),10,12,'TimeoutError')",accounts[role],source)
            ids[role]=await app.state.pool.fetchval("INSERT INTO recovery_events(account_id,source_id,phase,started_at,finished_at,checkpoint_before,checkpoint_after,error_type) VALUES($1,$2,'failed',now(),now(),10,12,'TimeoutError') RETURNING id",accounts[role],source)
    c.portal.call(seed)
    async def measured_finish():
        from signalflex import recovery_history
        peer=await app.state.pool.fetchval('SELECT s.telegram_peer_id FROM sources s JOIN recovery_runs r ON r.source_id=s.id WHERE r.account_id=$1',accounts['member'])
        run=await recovery_history.begin(app.state.pool,accounts['member'],peer)
        await app.state.pool.execute('UPDATE checkpoints SET last_message_id=15 WHERE account_id=$1',accounts['member'])
        await recovery_history.finish(app.state.pool,run,'completed',recovered_count=2)
    c.portal.call(measured_finish)
    assert c.get('/api/recovery/events').status_code==401
    rows=c.get('/api/recovery/events',headers=people['member'][0]).json()
    assert ids['member'] in [r['id'] for r in rows] and ids['owner'] not in [r['id'] for r in rows]
    current=c.get('/api/recovery',headers=people['member'][0]).json()
    assert any(r['scan_phase']=='completed' and r['last_recovery_at'] and r['error_type'] is None and r['recovered_count']==2 for r in current)
    assert c.get('/api/recovery/events?before='+str(ids['member']),headers=people['member'][0]).json()==[]
