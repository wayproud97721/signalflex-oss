from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from starlette.requests import Request
from signalflex import auth


@pytest.fixture
def jwt_setup(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537,key_size=2048)
    monkeypatch.setenv('AUTH_MODE','cloudflare')
    monkeypatch.setenv('OWNER_EMAIL','owner@gmail.com')
    monkeypatch.setenv('CF_ACCESS_ISSUER','https://test.cloudflareaccess.com')
    monkeypatch.setenv('CF_ACCESS_AUD','test-audience')
    monkeypatch.setattr(auth,'keys',lambda issuer:SimpleNamespace(get_signing_key_from_jwt=lambda token:SimpleNamespace(key=key.public_key())))
    now = datetime.now(timezone.utc)
    claims = {'iss':'https://test.cloudflareaccess.com','aud':'test-audience','sub':'user-id',
        'email':'owner@gmail.com','iat':now,'exp':now+timedelta(minutes=5)}
    return key,claims


def request(token):
    return Request({'type':'http','headers':[(b'cf-access-jwt-assertion',token.encode())]})


def test_valid_owner_signature(jwt_setup):
    key,claims = jwt_setup
    assert auth.verify_identity(request(jwt.encode(claims,key,algorithm='RS256'))) == 'owner@gmail.com'


@pytest.mark.parametrize('change',[{'email':17},{'aud':'other-app'},
    {'iss':'https://evil.cloudflareaccess.com'},{'exp':1},{'nbf':9999999999}])
def test_invalid_claims_denied(jwt_setup,change):
    key,claims = jwt_setup
    claims.update(change)
    with pytest.raises(HTTPException) as exc:
        auth.verify_identity(request(jwt.encode(claims,key,algorithm='RS256')))
    assert exc.value.status_code == 401


def test_wrong_signing_key_denied(jwt_setup):
    _,claims = jwt_setup
    other = rsa.generate_private_key(public_exponent=65537,key_size=2048)
    with pytest.raises(HTTPException):
        auth.verify_identity(request(jwt.encode(claims,other,algorithm='RS256')))


def test_algorithm_confusion_denied(jwt_setup):
    _,claims = jwt_setup
    with pytest.raises(HTTPException):
        auth.verify_identity(request(jwt.encode(claims,'attacker-controlled-secret-at-least-32-bytes',algorithm='HS256')))


def test_api_rejects_cross_origin_write_before_mutation(monkeypatch):
    import asyncio
    import httpx
    from signalflex.api import app
    monkeypatch.setenv('AUTH_MODE','development')
    monkeypatch.setenv('DASHBOARD_TOKEN','test-token')
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='https://signalflex.example.com') as client:
            response=await client.post('/api/accounts',json={'label':'test'},headers={
                'Authorization':'Bearer test-token','Origin':'https://attacker.example'})
            assert response.status_code==403
    asyncio.run(scenario())


def test_onboarding_route_cannot_be_called_without_auth(monkeypatch):
    import asyncio
    import httpx
    from signalflex.api import app
    monkeypatch.setenv('AUTH_MODE','cloudflare')
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='https://signalflex.example.com') as client:
            response=await client.post('/api/accounts/1/login/start',json={'phone':'+880123456789'})
            assert response.status_code==401
            assert response.headers['cache-control']=='no-store'
    asyncio.run(scenario())


def test_session_introspection_is_authenticated_and_uncacheable(monkeypatch):
    import asyncio
    import httpx
    from signalflex.api import app
    monkeypatch.setenv('AUTH_MODE','development')
    monkeypatch.setenv('DASHBOARD_TOKEN','test-token')
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='https://signalflex.example.com') as client:
            response=await client.get('/api/session',headers={'Authorization':'Bearer test-token'})
            assert response.status_code==200 and response.json()['authenticated'] is True
            assert response.headers['cache-control']=='no-store'
            assert (await client.get('/api/session')).status_code==401
    asyncio.run(scenario())


def test_validation_errors_do_not_echo_secret_inputs(monkeypatch):
    import asyncio
    import httpx
    from signalflex.api import app
    monkeypatch.setenv('AUTH_MODE','development')
    monkeypatch.setenv('DASHBOARD_TOKEN','test-token')
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='https://signalflex.example.com') as client:
            response=await client.post('/api/accounts/1/login/finish',headers={'Authorization':'Bearer test-token'},
                json={'password':{'unexpected':'DO_NOT_ECHO_SECRET'}})
            assert response.status_code==422
            assert 'DO_NOT_ECHO_SECRET' not in response.text
            assert response.headers['cache-control']=='no-store'
    asyncio.run(scenario())
