import os
import pytest
from fastapi.testclient import TestClient
from signalflex import password_auth
from signalflex.api import app
from signalflex.rate_limits import limiter


def test_password_hash_roundtrip():
    stored = password_auth.hash_password('correct horse')
    assert stored.startswith('scrypt$') and 'correct horse' not in stored
    assert password_auth.check_password('correct horse', stored)
    assert not password_auth.check_password('wrong', stored)
    assert not password_auth.check_password('x', None)
    assert not password_auth.check_password('x', 'garbage')


def test_auth_mode_defaults(monkeypatch):
    monkeypatch.delenv('AUTH_MODE', raising=False)
    monkeypatch.delenv('CF_ACCESS_ISSUER', raising=False)
    assert password_auth.auth_mode() == 'password'
    monkeypatch.setenv('CF_ACCESS_ISSUER', 'https://x.cloudflareaccess.com')
    assert password_auth.auth_mode() == 'cloudflare'
    monkeypatch.setenv('AUTH_MODE', 'password')
    assert password_auth.auth_mode() == 'password'


class As:
    """One identity on a shared client: keeps its own session cookie."""
    def __init__(self, client):
        self.client, self.token = client, None

    def __getattr__(self, method):
        if method == 'portal':
            return self.client.portal
        def call(path, **kwargs):
            self.client.cookies.clear()
            if self.token:
                self.client.cookies.set(password_auth.COOKIE, self.token)
            response = getattr(self.client, method)(path, **kwargs)
            if password_auth.COOKIE in response.cookies:
                self.token = response.cookies.get(password_auth.COOKIE) or None
            elif 'set-cookie' in response.headers and password_auth.COOKIE + '=""' in response.headers['set-cookie']:
                self.token = None
            return response
        return call


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_signup_pending_approval_and_isolation(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
    monkeypatch.setenv('AUTH_MODE', 'password')
    monkeypatch.setenv('AUTH_COOKIE_INSECURE', '1')
    monkeypatch.setenv('OWNER_EMAIL', 'boss@example.test')
    monkeypatch.setenv('OWNER_SETUP_CODE', 'setup-code-for-tests')
    limiter.entries.clear()
    base = 'http://testserver'
    signup = {'password': 'longpassword1', 'confirm_password': 'longpassword1', 'phone': '+880 1712-345678'}
    import asyncio
    from signalflex.migrate import migrate
    asyncio.run(migrate())
    with TestClient(app, base_url=base, raise_server_exceptions=False) as client:
        owner, member, stranger = As(client), As(client), As(client)
        async def cleanup():
            await app.state.pool.execute("DELETE FROM team_users WHERE email IN ('boss@example.test','new@example.test')")
        # Other tests own the workspace owner row: step it aside, then restore it.
        previous_owner = client.portal.call(app.state.pool.fetchval, "UPDATE team_users SET role='member' WHERE role='owner' RETURNING id")
        client.portal.call(cleanup)
        try:
            run_flow(owner, member, stranger, signup)
        finally:
            client.portal.call(cleanup)
            if previous_owner:
                client.portal.call(app.state.pool.execute, "UPDATE team_users SET role='owner' WHERE id=$1", previous_owner)


def run_flow(owner, member, stranger, signup):
    if True:
        assert stranger.get('/api/auth-mode').json() == {'mode': 'password', 'owner_setup': True}
        assert stranger.get('/api/session').status_code == 401
        assert stranger.get('/api/auth/me').status_code == 401
        # Owner email needs the setup code; nobody can claim it without.
        assert owner.post('/api/auth/signup', json={**signup, 'email': 'boss@example.test'}).status_code == 403
        assert owner.post('/api/auth/signup', json={**signup, 'email': 'boss@example.test', 'setup_code': 'nope'}).status_code == 403
        created = owner.post('/api/auth/signup', json={**signup, 'email': 'Boss@Example.test', 'setup_code': 'setup-code-for-tests'})
        assert created.status_code == 201, created.text
        assert created.json() == {'approval': 'approved'}
        assert owner.get('/api/session').json()['principal']['role'] == 'owner'
        assert stranger.get('/api/auth-mode').json()['owner_setup'] is False
        # Validation.
        assert member.post('/api/auth/signup', json={**signup, 'email': 'new@example.test', 'confirm_password': 'different1'}).status_code == 422
        assert member.post('/api/auth/signup', json={**signup, 'email': 'new@example.test', 'phone': '01712345678'}).status_code == 422
        assert member.post('/api/auth/signup', json={**signup, 'email': 'new@example.test', 'password': 'short', 'confirm_password': 'short'}).status_code == 422
        # A new member waits for approval and can do nothing.
        pending = member.post('/api/auth/signup', json={**signup, 'email': 'new@example.test'})
        assert pending.status_code == 201 and pending.json() == {'approval': 'pending'}
        assert member.post('/api/auth/signup', json={**signup, 'email': 'new@example.test'}).status_code == 429  # 5 per minute
        limiter.entries.clear()
        assert member.post('/api/auth/signup', json={**signup, 'email': 'new@example.test'}).status_code == 409
        assert member.get('/api/auth/me').json()['principal']['approval'] == 'pending'
        assert member.get('/api/session').status_code == 403
        assert member.get('/api/accounts').status_code == 403
        assert member.post('/api/accounts', json={'label': 'x'}).status_code == 403
        # A fresh login must not grant workspace access while approval is pending.
        assert member.post('/api/auth/logout').status_code == 200
        login = member.post('/api/auth/login', json={'email': 'new@example.test', 'password': signup['password']})
        assert login.status_code == 200
        assert login.json()['principal']['approval'] == 'pending'
        protected = ('session', 'accounts', 'overview', 'team', 'routing', 'infrastructure', 'ai/settings')
        for path in protected:
            assert stranger.get('/api/' + path).status_code == 401, path
            denied = member.get('/api/' + path)
            assert denied.status_code == 403, path
            assert set(denied.json()) == {'detail'}, path
        team = owner.get('/api/team').json()['users']
        row = next(u for u in team if u['email'] == 'new@example.test')
        assert row['approval'] == 'pending' and row['phone'] == '+8801712345678'
        assert member.post(f"/api/team/users/{row['id']}/approval", json={'approve': True}).status_code == 403
        assert owner.post(f"/api/team/users/{row['id']}/approval", json={'approve': True}).status_code == 200
        # Approved: a fresh workspace that cannot see the owner's accounts.
        owner_account = owner.post('/api/accounts', json={'label': 'owner_private_pw'}).json()['id']
        assert member.get('/api/session').json()['principal']['role'] == 'member'
        assert all(a['id'] != owner_account for a in member.get('/api/accounts').json())
        assert member.get('/api/team').status_code == 403
        assert member.get('/api/routing').status_code == 403
        # Sign out, wrong password, sign in again.
        assert member.post('/api/auth/logout').status_code == 200
        assert member.get('/api/session').status_code == 401
        assert member.post('/api/auth/login', json={'email': 'new@example.test', 'password': 'bad-password'}).status_code == 401
        assert member.post('/api/auth/login', json={'email': 'nobody@example.test', 'password': 'bad-password'}).status_code == 401
        assert member.post('/api/auth/login', json={'email': 'NEW@example.test', 'password': 'longpassword1'}).status_code == 200
        assert member.get('/api/session').status_code == 200
        # Rejection ends every session.
        assert owner.post(f"/api/team/users/{row['id']}/approval", json={'approve': False}).status_code == 200
        assert member.get('/api/session').status_code == 401
        member.post('/api/auth/login', json={'email': 'new@example.test', 'password': 'longpassword1'})
        for path in protected:
            assert member.get('/api/' + path).status_code == 403, path
        # A second browser may be revoked without affecting another account or this session.
        endpoint = '/api/auth/logout-others'
        credentials = {'current_password': 'longpassword1'}
        assert member.post(endpoint, json=credentials).status_code == 403
        assert stranger.post(endpoint, json=credentials).status_code == 401
        login = {'email': 'boss@example.test', 'password': 'longpassword1'}
        assert stranger.post('/api/auth/login', json=login).status_code == 200
        assert owner.post(endpoint, json={'current_password':'incorrect'}).status_code == 403
        assert stranger.get('/api/session').status_code == 200
        assert owner.post(endpoint, json=credentials).json() == {'revoked': 1}
        assert stranger.get('/api/session').status_code == 401
        assert owner.get('/api/session').status_code == 200
        assert member.get('/api/auth/me').status_code == 200
        assert owner.post(endpoint, json=credentials).json() == {'revoked': 0}
        assert stranger.post('/api/auth/login', json=login).status_code == 200
        # Password change keeps the current device signed in.
        changed = owner.post('/api/auth/password', json={'current_password': 'longpassword1', 'new_password': 'newpassword22', 'confirm_password': 'newpassword22'})
        assert changed.status_code == 200, changed.text
        assert stranger.get('/api/session').status_code == 401
        assert owner.get('/api/session').status_code == 200
        owner.portal.call(app.state.pool.execute, "DELETE FROM accounts WHERE id=$1", owner_account)
        owner.portal.call(app.state.pool.execute, "UPDATE accounts SET owner_user_id=NULL WHERE owner_user_id IN (SELECT id FROM team_users WHERE email='boss@example.test')")
