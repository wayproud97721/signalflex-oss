import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
import pytest
from telethon import types
from test_z_api_privacy import workspace
from signalflex import onboarding

pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated migrated PostgreSQL required')

@pytest.mark.parametrize('restricted',[True,False])
def test_metadata_registration_and_activation_gate(workspace,monkeypatch,restricted):
    c,owner,people,accounts=workspace
    account=accounts['owner']
    peer=-int(uuid.uuid4().hex[:10],16)
    entity=types.Channel(id=abs(peer),title='Metadata test',photo=types.ChatPhotoEmpty(),date=None,broadcast=True,noforwards=restricted)
    dialog=SimpleNamespace(id=peer,entity=entity,is_channel=True,is_group=False)
    @asynccontextmanager
    async def client(*args):
        async def dialogs():return [dialog]
        yield SimpleNamespace(get_dialogs=dialogs)
    monkeypatch.setattr(onboarding,'account_client',client)
    r=c.post('/api/sources',headers=owner,json={'title':'Metadata test','peer_id':str(peer),'account_id':account})
    assert r.status_code==201,r.text
    source=r.json();assert source['enabled'] is False
    assert source['copying_restricted'] is restricted
    sid=source['id']
    assert c.put(f'/api/accounts/{account}/sources/{sid}',headers=owner).status_code==200
    response=c.patch(f'/api/sources/{sid}',headers=owner,json={'enabled':True})
    assert response.status_code==(409 if restricted else 200),response.text
    saved=next(s for s in c.get('/api/sources',headers=owner).json() if s['id']==sid)
    assert saved['enabled'] is (not restricted)
    if restricted:
        async def db_guard():
            import asyncpg
            with pytest.raises(asyncpg.CheckViolationError):
                await c.app.state.pool.execute('UPDATE sources SET enabled=true WHERE id=$1',sid)
        c.portal.call(db_guard)


def test_restriction_lift_is_detected_by_recheck_and_remap(workspace,monkeypatch):
    c,owner,people,accounts=workspace
    account=accounts['owner']
    peer=-int(uuid.uuid4().hex[:10],16)
    state={'restricted':True}
    @asynccontextmanager
    async def client(*args):
        entity=types.Channel(id=abs(peer),title='Lift test',photo=types.ChatPhotoEmpty(),date=None,broadcast=True,noforwards=state['restricted'])
        async def dialogs():return [SimpleNamespace(id=peer,entity=entity,is_channel=True,is_group=False)]
        yield SimpleNamespace(get_dialogs=dialogs)
    monkeypatch.setattr(onboarding,'account_client',client)
    async def session():
        await c.app.state.pool.execute("INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id) VALUES($1,'x',$2) ON CONFLICT DO NOTHING",account,int(uuid.uuid4().hex[:12],16))
    c.portal.call(session)
    source=c.post('/api/sources',headers=owner,json={'title':'Lift test','peer_id':str(peer),'account_id':account}).json()
    sid=source['id'];assert source['copying_restricted'] is True
    assert c.post(f'/api/sources/{sid}/recheck',headers=owner).json()['copying_restricted'] is True
    state['restricted']=False
    rechecked=c.post(f'/api/sources/{sid}/recheck',headers=owner)
    assert rechecked.status_code==200,rechecked.text
    assert rechecked.json()['copying_restricted'] is False and rechecked.json()['enabled'] is False
    assert c.patch(f'/api/sources/{sid}',headers=owner,json={'enabled':True}).status_code==200
    state['restricted']=True
    assert c.put(f'/api/accounts/{account}/sources/{sid}',headers=owner).status_code==200
    saved=next(s for s in c.get('/api/sources',headers=owner).json() if s['id']==sid)
    assert saved['copying_restricted'] is True and saved['enabled'] is False
    for headers,_ in people.values():
        assert c.post(f'/api/sources/{sid}/recheck',headers=headers).status_code==409
