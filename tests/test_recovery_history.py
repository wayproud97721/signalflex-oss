import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from signalflex import recovery_history as history

class Context:
    def __init__(self,value):self.value=value
    async def __aenter__(self):return self.value
    async def __aexit__(self,*args):pass

@pytest.mark.parametrize('before,after,old_error,error,events',[
    (5,5,None,None,0),(5,8,None,None,1),
    (5,5,None,ValueError('SECRET'),1),
    (5,5,'ValueError',ValueError('SECRET'),0),
    (5,5,'ValueError',None,1),
])
def test_scan_events_only_for_checkpoint_or_error_transition(before,after,old_error,error,events):
    async def scenario():
        old={'checkpoint_before':before,'error_type':old_error}
        row={'account_id':1,'source_id':2,'started_at':1,'finished_at':2,
             'checkpoint_before':before,'checkpoint_after':after}
        conn=SimpleNamespace(fetchrow=AsyncMock(side_effect=[old,row]),execute=AsyncMock())
        conn.transaction=lambda:Context(conn)
        pool=SimpleNamespace(acquire=lambda:Context(conn))
        await history.finish(pool,1,'failed' if error else 'completed',error)
        assert conn.execute.await_count==events
        assert 'SECRET' not in str(conn.fetchrow.call_args_list)+str(conn.execute.call_args_list)
        if events:assert conn.execute.call_args.args[-1] is None
    asyncio.run(scenario())

def test_scan_begin_upserts_latest_state_without_history_deletion():
    async def scenario():
        pool=SimpleNamespace(fetchval=AsyncMock(return_value=7))
        assert await history.begin(pool,1,-2)==7
        sql=pool.fetchval.call_args.args[0]
        assert 'ON CONFLICT(account_id,source_id)' in sql
        assert 'DELETE' not in sql
    asyncio.run(scenario())
