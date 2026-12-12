"""An old queue entry cannot be replayed into a newly selected topic."""
import json
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from signalflex.management import original_route_verified


@pytest.mark.parametrize('stored,current,binding_thread,expected',[
    (None,None,None,True),(10,10,10,True),(10,20,20,False),
    (None,10,10,False),(10,None,None,False),(10,10,20,False),
])
def test_recovery_requires_original_topic(monkeypatch,stored,current,binding_thread,expected):
    monkeypatch.setattr('signalflex.management.delivery_bot_configuration',AsyncMock(return_value={'id':77}))
    binding={'bot_id':77,'peer_id':-100123}
    if binding_thread is not None: binding['thread_id']=binding_thread
    values={'destination':'-100123','destination_thread_id':str(current) if current else None,
            'delivery_bot_destination_verified':json.dumps(binding)}
    async def fetch(query):
        return next(value for key,value in values.items() if f"key='{key}'" in query)
    conn=SimpleNamespace(fetchval=fetch)
    assert asyncio.run(original_route_verified(conn,{'destination_peer_id':-100123,'destination_thread_id':stored})) is expected


@pytest.mark.parametrize('marker,eligible,allowed',[
    (None,True,True),(None,False,False),(None,None,False),
    ('Configuration changed; automatic replay prohibited',False,False),
    ('Fresh start; automatic replay prohibited',True,False),
])
def test_fresh_start_prevents_delivery_replay(marker,eligible,allowed):
    from signalflex.management import require_replay_eligible
    from fastapi import HTTPException
    conn=SimpleNamespace(fetchval=AsyncMock(return_value=eligible))
    call=require_replay_eligible(conn,{'last_error':marker,'message_id':77})
    if allowed:asyncio.run(call)
    else:
        with pytest.raises(HTTPException) as exc:asyncio.run(call)
        assert exc.value.status_code==409
        assert 'historical replay' in exc.value.detail
    if marker=='Fresh start; automatic replay prohibited':conn.fetchval.assert_not_awaited()
