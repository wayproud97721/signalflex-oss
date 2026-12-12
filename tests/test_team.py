import os
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
import pytest
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from signalflex import auth
from signalflex.api import app

@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')
def test_email_bound_single_use_invites_scopes_roles_and_revocation(monkeypatch):
    monkeypatch.setenv('DATABASE_URL',os.environ['TEST_DATABASE_URL'])
    monkeypatch.setenv('AUTH_MODE','cloudflare')
    monkeypatch.setenv('OWNER_EMAIL','development@gmail.com')
    monkeypatch.setenv('CF_ACCESS_ISSUER','https://test.cloudflareaccess.com')
    monkeypatch.setenv('CF_ACCESS_AUD','team-test')
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    monkeypatch.setattr(auth,'keys',lambda issuer:SimpleNamespace(get_signing_key_from_jwt=lambda token:SimpleNamespace(key=key.public_key())))
    def headers(email):
        now=datetime.now(timezone.utc)
        token=jwt.encode({'iss':'https://test.cloudflareaccess.com','aud':'team-test','sub':email,
            'email':email,'iat':now,'exp':now+timedelta(minutes=5)},key,algorithm='RS256')
        return {'cf-access-jwt-assertion':token}
    owner=headers('development@gmail.com'); member=headers('member@example.test'); stranger=headers('stranger@example.test')
    with TestClient(app,raise_server_exceptions=False) as c:
        assert c.get('/api/session',headers=stranger).status_code==403
        assert c.get('/api/session',headers=owner).json()['principal']['role']=='owner'
        invitation=c.post('/api/team/invites',headers=owner,json={'email':'Member@Example.Test'})
        assert invitation.status_code==201,invitation.text
        token=invitation.json()['token']
        assert c.post('/api/team/accept',headers=stranger,json={'token':token}).status_code==403
        accepted=c.post('/api/team/accept',headers=member,json={'token':token})
        assert accepted.status_code==200,accepted.text
        uid=accepted.json()['principal']['id']
        assert c.post('/api/team/accept',headers=member,json={'token':token}).status_code==403
        assert c.get('/api/session',headers=member).json()['principal']['role']=='member'
        assert c.get('/api/team',headers=member).status_code==403
        assert c.get('/api/operational-settings',headers=member).status_code==403
        assert c.post('/api/team/invites',headers=member,json={'email':'escalation@example.test','role':'manager'}).status_code==403
        assert c.patch(f'/api/team/users/{uid}',headers=owner,json={'role':'owner'}).status_code==422
        account=c.post('/api/accounts',headers=owner,json={'label':'owner_scope_test'}).json()['id']
        assert c.get(f'/api/accounts/{account}/dialogs',headers=member).status_code==403
        assert all(row['id']!=account for row in c.get('/api/accounts',headers=member).json())
        assert c.patch(f'/api/team/users/{uid}',headers=owner,json={'role':'manager'}).status_code==200
        assert c.put(f'/api/team/users/{uid}/accounts/{account}',headers=owner).status_code==200
        assert any(row['id']==account for row in c.get('/api/accounts',headers=member).json())
        assert c.post(f'/api/accounts/{account}/login/start',headers=member,json={'phone':'+880123456789'}).status_code==403
        assert c.patch(f'/api/team/users/{uid}',headers=owner,json={'role':'member'}).status_code==200
        assert all(row['id']!=account for row in c.get('/api/accounts',headers=member).json())
        own_account=c.post('/api/accounts',headers=member,json={'label':'member_revoke_session'}).json()['id']
        async def saved_session():
            await app.state.pool.execute("INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id) VALUES($1,'encrypted-placeholder',991234)",own_account)
            await app.state.pool.execute("INSERT INTO app_settings(key,value) VALUES('destination','-991234'),('delivery_account',$1) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",str(own_account))
        c.portal.call(saved_session)
        assert c.patch(f'/api/team/users/{uid}/status',headers=member,json={'active':False}).status_code==403
        assert c.patch(f'/api/team/users/{uid}/status',headers=owner,json={'active':False}).status_code==200
        assert c.get('/api/session',headers=member).status_code==403
        assert c.portal.call(app.state.pool.fetchval,'SELECT count(*) FROM account_sessions WHERE account_id=$1',own_account)==1
        assert c.patch(f'/api/team/users/{uid}/status',headers=owner,json={'active':True}).status_code==200
        assert c.get('/api/session',headers=member).status_code==200
        assert c.portal.call(app.state.pool.fetchval,'SELECT enabled FROM accounts WHERE id=$1',own_account) is False
        async def reject_revoke_audit():
            await app.state.pool.execute("""CREATE FUNCTION reject_team_audit_test() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN IF NEW.action LIKE 'team_user_changed:%:revoked' THEN RAISE EXCEPTION 'simulated audit failure'; END IF; RETURN NEW; END $$;
                CREATE TRIGGER reject_team_audit_test BEFORE INSERT ON audit_events FOR EACH ROW EXECUTE FUNCTION reject_team_audit_test()""")
        c.portal.call(reject_revoke_audit)
        try:
            assert c.delete(f'/api/team/users/{uid}',headers=owner).status_code==500
            assert c.get('/api/session',headers=member).status_code==200
            assert c.portal.call(app.state.pool.fetchval,'SELECT count(*) FROM account_sessions WHERE account_id=$1',own_account)==1
        finally:
            c.portal.call(app.state.pool.execute,'DROP TRIGGER reject_team_audit_test ON audit_events; DROP FUNCTION reject_team_audit_test()')
        assert c.delete(f'/api/team/users/{uid}',headers=owner).status_code==200
        assert c.portal.call(app.state.pool.fetchval,'SELECT count(*) FROM account_sessions WHERE account_id=$1',own_account)==0
        assert c.portal.call(app.state.pool.fetchval,"SELECT value FROM app_settings WHERE key='destination'") is None
        assert c.get('/api/session',headers=member).status_code==403
        assert c.patch(f'/api/team/users/{uid}/status',headers=owner,json={'active':False}).status_code==409
        assert c.patch(f'/api/team/users/{uid}/status',headers=owner,json={'active':True}).status_code==409
        expired=c.post('/api/team/invites',headers=owner,json={'email':'expired@example.test'}).json()
        c.portal.call(app.state.pool.execute,"UPDATE team_invites SET expires_at=now()-interval '1 second' WHERE id=$1",expired['id'])
        assert c.post('/api/team/accept',headers=headers('expired@example.test'),json={'token':expired['token']}).status_code==403
        listing=c.get('/api/team',headers=owner).json()
        assert token not in str(listing) and 'token_hash' not in str(listing)
        owner_id=next(row['id'] for row in listing['users'] if row['role']=='owner')
        assert c.delete(f'/api/team/users/{owner_id}',headers=owner).status_code==403
