"""Authorization/privacy contract against TEST_DATABASE_URL only; no Telegram calls."""
import os
import asyncio
import uuid
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
import jwt
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from signalflex import auth
from signalflex.api import app
from signalflex.runtime import Runtime

pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated migrated PostgreSQL required')

@pytest.fixture
def workspace(monkeypatch):
    monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
    from signalflex.migrate import migrate
    asyncio.run(migrate())
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('AUTH_MODE','cloudflare')
    monkeypatch.setenv('OWNER_EMAIL','development@gmail.com')
    monkeypatch.setenv('CF_ACCESS_ISSUER','https://privacy.cloudflareaccess.com')
    monkeypatch.setenv('CF_ACCESS_AUD','privacy-test')
    monkeypatch.setattr(Runtime,'start',AsyncMock())
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    monkeypatch.setattr(auth,'keys',lambda issuer:SimpleNamespace(get_signing_key_from_jwt=lambda token:SimpleNamespace(key=key.public_key())))
    def headers(email):
        now=datetime.now(timezone.utc)
        return {'cf-access-jwt-assertion':jwt.encode({'iss':'https://privacy.cloudflareaccess.com','aud':'privacy-test','sub':email,'email':email,'iat':now,'exp':now+timedelta(minutes=5)},key,algorithm='RS256')}
    suffix=uuid.uuid4().hex[:12]
    with TestClient(app) as c:
        owner=headers('development@gmail.com')
        assert c.get('/api/session',headers=owner).status_code==200
        people={}
        for role in ('member','manager'):
            email=role+suffix+'@example.test';h=headers(email)
            invitation=c.post('/api/team/invites',headers=owner,json={'email':email,'role':role})
            assert invitation.status_code==201,invitation.text
            accepted=c.post('/api/team/accept',headers=h,json={'token':invitation.json()['token']})
            assert accepted.status_code==200,accepted.text
            people[role]=(h,accepted.json()['principal']['id'])
        accounts={}
        for role,h in [('owner',owner),('member',people['member'][0])]:
            response=c.post('/api/accounts',headers=h,json={'label':'privacy_'+role+'_'+suffix})
            assert response.status_code==201,response.text
            accounts[role]=response.json()['id']
        yield c,owner,people,accounts


def account_writes(account):
    base='/api/accounts/'+str(account)
    return [('POST',base+'/login/start',{'phone':'+880123456789'}),('POST',base+'/login/finish',{'code':'12345'}),('POST',base+'/login/cancel',None),('POST',base+'/disconnect',None),('PATCH',base,{'enabled':True}),('DELETE',base,None)]


def test_direct_api_rejects_missing_identity_and_cross_account_access(workspace):
    c,owner,people,accounts=workspace
    member=people['member'][0];other=accounts['owner']
    for method,path,body in account_writes(other):
        assert c.request(method,path,json=body).status_code==401,(method,path)
        response=c.request(method,path,headers=member,json=body)
        assert response.status_code==403,(method,path,response.text)
    for path in ('overview','history','deliveries','accounts','sources','mappings','settings','recovery','alerts','audit','team','operational-settings','operational/bot'):
        assert c.get('/api/'+path).status_code==401,path
    assert c.get(f'/api/accounts/{other}/dialogs',headers=member).status_code==403
    mutations=[('PUT','/api/setup/telegram-api',{'api_id':123,'api_hash':'a'*32}),('PUT','/api/setup/destination',{'account_id':other,'peer_id':'-1001'}),('PUT','/api/setup/activation',{'enabled':False}),('DELETE','/api/setup/destination',None),('POST','/api/deliveries/1/retry',None),('POST','/api/deliveries/1/reconcile',{'destination_message_ids':[1],'reason':'Verified receipt'}),('POST','/api/alerts/1/resolve',None),('PUT','/api/operational-settings',{'policy':{'retry_limit':3}}),('PATCH','/api/operational/bot',{'name':'Unwanted change'}),('DELETE','/api/operational/bot',None),('POST','/api/operational/bot/test',None)]
    for method,path,body in mutations:
        response=c.request(method,path,headers=member,json=body)
        assert response.status_code==403,(method,path,response.text)
    for method,body in [('GET',None),('PUT',{'token':'123456789:'+'a'*32}),('DELETE',None)]:
        assert c.request(method,'/api/setup/delivery-bot',json=body).status_code==401
        for headers in (member,people['manager'][0]):
            assert c.request(method,'/api/setup/delivery-bot',headers=headers,json=body).status_code==403
    owned=c.get('/api/accounts',headers=member).json()
    assert accounts['member'] in [r['id'] for r in owned]
    assert other not in [r['id'] for r in owned]


def test_assigned_manager_cannot_replace_or_disconnect_holder_session(workspace):
    c,owner,people,accounts=workspace
    manager,uid=people['manager'];account=accounts['owner']
    assert c.put(f'/api/team/users/{uid}/accounts/{account}',headers=owner).status_code==200
    assert account in [r['id'] for r in c.get('/api/accounts',headers=manager).json()]
    for method,path,body in account_writes(account):
        if method=='PATCH':continue  # Manager may manage assigned configuration.
        response=c.request(method,path,headers=manager,json=body)
        assert response.status_code==403,(method,path,response.text)


def test_history_is_scoped_metadata_only_even_for_owner(workspace):
    c,owner,people,accounts=workspace
    secret='PRIVATE_CONTENT_SENTINEL_'+uuid.uuid4().hex
    mids={}
    async def seed():
        pool=app.state.pool
        for role,account in accounts.items():
            peer=-int(uuid.uuid4().int%100000000+1000000)
            sid=await pool.fetchval('INSERT INTO sources(telegram_peer_id,title,enabled) VALUES($1,$2,false) RETURNING id',peer,'Metadata test')
            await pool.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2)',account,sid)
            mid=await pool.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at,text,entities_json,media_reference,captured_by_account_id) VALUES($1,1,now(),now(),$2,'[]',$3,$4) RETURNING id",sid,secret,'{"kind":"album","members":[{"text":"'+secret+'"}]}',account)
            await pool.execute("INSERT INTO deliveries(message_id,destination_peer_id,status,attempt_count,next_attempt_at) VALUES($1,-999,'pending',0,now())",mid)
            mids[role]=mid
    c.portal.call(seed)
    forbidden={'text','entities_json','media_reference','caption','raw_content','message_body'}
    for who,h in [('owner',owner),('member',people['member'][0])]:
        for endpoint in ('history','deliveries'):
            response=c.get('/api/'+endpoint,headers=h)
            assert response.status_code==200,response.text
            assert secret not in response.text
            for row in response.json():assert not forbidden.intersection(row),row.keys()
        rows=c.get('/api/history',headers=h).json();ids={r['id'] for r in rows}
        assert mids['member'] in ids
        if who=='member':assert mids['owner'] not in ids
        else:assert mids['owner'] in ids
    filtered=c.get('/api/history',headers=people['member'][0],params={'account':accounts['owner']})
    assert filtered.status_code in (200,403)
    if filtered.status_code==200:assert filtered.json()==[]


def test_individual_peer_cannot_be_created_as_source(workspace):
    c,owner,people,accounts=workspace
    for h in (owner,people['member'][0]):
        response=c.post('/api/sources',headers=h,json={'title':'Private individual','peer_id':'12345678'})
        assert response.status_code in (403,422),response.text



def test_infrastructure_requires_active_owner_or_manager(workspace):
    c,owner,people,_=workspace
    path='/api/infrastructure'
    manager,uid=people['manager']
    assert c.get(path).status_code==401
    assert c.get(path,headers=people['member'][0]).status_code==403
    for headers in (owner,manager):
        response=c.get(path,headers=headers)
        assert response.status_code==200,response.text
        assert response.headers['cache-control']=='no-store'
        assert isinstance(response.json(),dict)
        body=response.json()
        assert body['service']['database']['status']=='up' and body['overall']['status'] in ('unknown','healthy','warning','critical')
        assert body['host']=={'status':'unconfigured'}
    assert c.delete(f'/api/team/users/{uid}',headers=owner).status_code==200
    assert c.get(path,headers=manager).status_code==403


def test_owner_can_discover_and_assign_member_sources_but_cannot_take_over_login(workspace,monkeypatch):
    from contextlib import asynccontextmanager
    from telethon import types
    from signalflex import onboarding
    c,owner,people,accounts=workspace
    account=accounts['member']
    peer=-int(uuid.uuid4().hex[:10],16)
    entity=types.Channel(id=abs(peer),title='Trading signals',photo=types.ChatPhotoEmpty(),date=None,broadcast=True)
    dialog=SimpleNamespace(id=peer,name='Trading signals',entity=entity,is_channel=True,is_group=False)
    telegram=AsyncMock()
    telegram.return_value=SimpleNamespace(filters=[])
    telegram.get_dialogs=AsyncMock(return_value=[dialog])
    telegram.send_code_request=AsyncMock()
    used=[]
    @asynccontextmanager
    async def authorized_client(pool,account_id):
        used.append(account_id)
        yield telegram
    monkeypatch.setattr(onboarding,'account_client',authorized_client)
    discovery=c.get(f'/api/accounts/{account}/dialogs',headers=owner)
    assert discovery.status_code==200,discovery.text
    assert discovery.json()==[{'peer_id':str(peer),'title':'Trading signals','restricted':False,
        'is_channel':True,'is_group':False,'is_private':True,'is_forum':False,'folders':[]}]
    source=c.post('/api/sources',headers=owner,json={'account_id':account,'peer_id':str(peer),'title':'Trading signals'})
    assert source.status_code==201,source.text
    sid=source.json()['id']
    assert c.put(f'/api/accounts/{account}/sources/{sid}',headers=owner).status_code==200
    assert {'account_id':account,'source_id':sid} in c.get('/api/mappings',headers=owner).json()
    assert {'account_id':account,'source_id':sid} in c.get('/api/mappings',headers=people['member'][0]).json()
    assert used==[account,account,account]
    for suffix,body in [('start',{'phone':'+880123456789'}),('finish',{'code':'12345'}),('finish',{'password':'not-a-real-password'})]:
        assert c.post(f'/api/accounts/{account}/login/{suffix}',headers=owner,json=body).status_code==403
    telegram.send_code_request.assert_not_awaited()
    rows=c.get('/api/accounts',headers=owner).json()
    record=next(r for r in rows if r['id']==account)
    assert record['can_authorize'] is False
    assert not {'encrypted_session','session_secret_ref','phone','password'}.intersection(record)


def test_routing_retired_delivery_cannot_be_retried_but_normal_failure_can(workspace):
    c,owner,_,accounts=workspace
    async def seed():
        pool=app.state.pool
        peer=-int(uuid.uuid4().hex[:10],16)
        source=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES($1,'Retry routing test') RETURNING id",peer)
        mid=await pool.fetchval('INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_by_account_id) VALUES($1,1,now(),$2) RETURNING id',source,accounts['owner'])
        retired=await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,status,last_error) VALUES($1,-991,'failed','Configuration changed; automatic replay prohibited') RETURNING id",mid)
        normal=await pool.fetchval("INSERT INTO deliveries(message_id,destination_peer_id,status,last_error) VALUES($1,-992,'failed','Definitive API rejection') RETURNING id",mid)
        from signalflex.secrets import encrypt
        import json
        for key,value in [('destination','-992'),('delivery_bot',encrypt(json.dumps({'id':42,'token':'test'}))),('delivery_bot_destination_verified',json.dumps({'bot_id':42,'peer_id':-992}))]:
            await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value',key,value)
        return retired,normal
    retired,normal=c.portal.call(seed)
    assert c.post(f'/api/deliveries/{retired}/retry',headers=owner).status_code==409
    assert c.portal.call(app.state.pool.fetchval,'SELECT status FROM deliveries WHERE id=$1',retired)=='failed'
    assert c.post(f'/api/deliveries/{normal}/retry',headers=owner).status_code==200
    assert c.portal.call(app.state.pool.fetchval,'SELECT status FROM deliveries WHERE id=$1',normal)=='pending'

def test_overview_metrics_are_owner_only(workspace):
    c, owner, people, _ = workspace
    path = '/api/overview/metrics'
    assert c.get(path).status_code == 401
    for role in ('manager', 'member'):
        assert c.get(path, headers=people[role][0]).status_code == 403
    response = c.get(path, headers=owner)
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'no-store'
    assert len(response.json()['hourly']) == 24
