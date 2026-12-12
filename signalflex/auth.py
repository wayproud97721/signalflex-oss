"""Verified Access identity and server-side invite membership authorization."""
import os
import asyncio
import re
import secrets
from functools import lru_cache
import jwt
from fastapi import Request, HTTPException
from signalflex.password_auth import auth_mode, session_user

@lru_cache(maxsize=4)
def keys(issuer):
    return jwt.PyJWKClient(issuer + '/cdn-cgi/access/certs',timeout=5)

def verify_identity(request:Request):
    if auth_mode()=='password':
        raise HTTPException(401,'Unauthorized')
    if os.environ.get('AUTH_MODE')=='development':
        expected=os.environ.get('DASHBOARD_TOKEN','')
        supplied=request.headers.get('authorization','')
        if expected and secrets.compare_digest(supplied.encode(),('Bearer '+expected).encode()):
            return os.environ.get('OWNER_EMAIL','development@gmail.com').lower()
    else:
        issuer=os.environ.get('CF_ACCESS_ISSUER','').rstrip('/')
        audience=os.environ.get('CF_ACCESS_AUD','')
        token=request.headers.get('cf-access-jwt-assertion','')
        if re.fullmatch(r'https://[a-z0-9-]+\.cloudflareaccess\.com',issuer) and audience and token:
            try:
                key=keys(issuer).get_signing_key_from_jwt(token)
                claims=jwt.decode(token,key.key,algorithms=['RS256'],issuer=issuer,audience=audience,
                    options={'require':['exp','iat','iss','aud','sub','email']})
                email=claims['email']
                if isinstance(email,str) and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email):
                    return email.lower()
            except (jwt.PyJWTError,ValueError,TypeError):
                pass
    raise HTTPException(401,'Unauthorized')

async def identity_email(request:Request):
    """Verified email for this request, whatever the approval state."""
    if auth_mode()=='password':
        user=await session_user(request)
        if user is None:
            raise HTTPException(401,'Unauthorized')
        return user['email']
    return await asyncio.to_thread(verify_identity,request)

async def authorize(request:Request):
    if auth_mode()=='password':
        user=await session_user(request)
        if user is None:
            raise HTTPException(401,'Unauthorized')
        if user['approval']=='pending':
            raise HTTPException(403,'Your account is waiting for owner approval')
        if user['approval']!='approved' or not user['active']:
            raise HTTPException(403,'This account does not have workspace access')
        principal={k:user[k] for k in ('id','email','role','active')}
        await request.app.state.pool.execute('''UPDATE team_users SET last_active_at=now() WHERE id=$1
            AND (last_active_at IS NULL OR last_active_at<now()-interval '1 minute')''',principal['id'])
        request.state.principal=principal
        return principal
    email=await asyncio.to_thread(verify_identity,request)
    owner=os.environ.get('OWNER_EMAIL','development@gmail.com' if os.getenv('AUTH_MODE')=='development' else '').lower()
    pool=getattr(request.app.state,'pool',None)
    # Isolated local ASGI tests may omit lifespan; never applies in production.
    if pool is None and os.getenv('AUTH_MODE')=='development':
        principal={'id':0,'email':email,'role':'owner','active':True}
    else:
        if email==owner and owner.endswith('@gmail.com'):
            async with pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
                    await conn.execute("INSERT INTO team_users(email,role) VALUES($1,'owner') ON CONFLICT DO NOTHING",owner)
                    principal=await conn.fetchrow("SELECT id,email,role,active FROM team_users WHERE email=$1",email)
                    if principal and principal['role']=='owner':
                        await conn.execute('UPDATE accounts SET owner_user_id=$1 WHERE owner_user_id IS NULL',principal['id'])
        else:
            principal=await pool.fetchrow('SELECT id,email,role,active FROM team_users WHERE email=$1',email)
        if not principal or not principal['active']:
            raise HTTPException(403,'An active invitation-based membership is required')
        await pool.execute('''UPDATE team_users SET last_active_at=now() WHERE id=$1
            AND (last_active_at IS NULL OR last_active_at<now()-interval '1 minute')''',principal['id'])
    request.state.principal=dict(principal)
    return request.state.principal

def require_owner(request:Request):
    if request.state.principal['role']!='owner':
        raise HTTPException(403,'Owner permission required')

async def visible_account_ids(request:Request):
    principal=request.state.principal
    if principal['role']=='owner':
        return None
    rows=await request.app.state.pool.fetch('''SELECT id FROM accounts WHERE archived_at IS NULL
        AND (owner_user_id=$1 OR ($2='manager' AND id IN (SELECT account_id FROM account_assignments WHERE user_id=$1)))''',principal['id'],principal['role'])
    return [row['id'] for row in rows]

async def require_account(request:Request,account_id:int):
    ids=await visible_account_ids(request)
    if ids is not None and account_id not in ids:
        raise HTTPException(403,'Account permission required')

def capabilities(principal):
    return {'manage_team':principal['role']=='owner','manage_system':principal['role']=='owner',
        'manage_own_accounts':True,'manage_assigned_accounts':principal['role'] in ('owner','manager')}


async def owner_authorize(request:Request):
    principal=await authorize(request)
    require_owner(request)
    return principal

async def require_account_owner(request:Request,account_id:int):
    if request.state.principal['role']=='owner':
        return
    holder=await request.app.state.pool.fetchval('SELECT owner_user_id FROM accounts WHERE id=$1 AND archived_at IS NULL',account_id)
    if holder != request.state.principal['id']:
        raise HTTPException(403,'Account holder permission required')
