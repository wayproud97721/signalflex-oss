"""In-app email/password sign-in with owner approval.

New sign-ups are stored as pending members and cannot reach any workspace API
until the owner approves them. Passwords are hashed with scrypt; sessions are
random tokens kept only as SHA-256 hashes and sent in an HttpOnly cookie.
"""
import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from signalflex.rate_limits import enforce

router = APIRouter()
COOKIE = 'sf_session'
SESSION_DAYS = 30
EMAIL_PATTERN = r'^[^\s@]+@[^\s@]+\.[^\s@]+$'
PHONE_PATTERN = re.compile(r'^\+[1-9]\d{6,14}$')
SCRYPT = dict(n=2**14, r=8, p=1)


def auth_mode():
    mode = os.environ.get('AUTH_MODE', '').strip().lower()
    if mode in ('development', 'cloudflare', 'password'):
        return mode
    # Older deployments configured Cloudflare Access without AUTH_MODE.
    return 'cloudflare' if os.environ.get('CF_ACCESS_ISSUER') else 'password'


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
    encode = lambda value: base64.b64encode(value).decode()
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${encode(salt)}${encode(digest)}"


def check_password(password: str, stored: str | None) -> bool:
    try:
        scheme, n, r, p, salt, digest = (stored or '').split('$')
        if scheme != 'scrypt':
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


# Equalizes response time for unknown emails.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def session_token(request: Request) -> str:
    return request.cookies.get(COOKIE, '')


async def session_user(request: Request):
    """The signed-in team member for this request, approved or not."""
    token = session_token(request)
    pool = getattr(request.app.state, 'pool', None)
    if not token or len(token) > 200 or pool is None:
        return None
    row = await pool.fetchrow('''SELECT u.id,u.email,u.role,u.active,u.approval,u.display_name,u.phone,s.last_seen_at
        FROM auth_sessions s JOIN team_users u ON u.id=s.user_id
        WHERE s.token_hash=$1 AND s.expires_at>now()''', token_hash(token))
    if row is None:
        return None
    await pool.execute('''UPDATE auth_sessions SET last_seen_at=now(),expires_at=now()+$2::integer*interval '1 day'
        WHERE token_hash=$1 AND last_seen_at<now()-interval '5 minutes' ''', token_hash(token), SESSION_DAYS)
    user = dict(row)
    user.pop('last_seen_at')
    return user


def client_ip(request: Request) -> str:
    return request.headers.get('cf-connecting-ip') or (request.client.host if request.client else 'unknown')


def set_cookie(response: Response, token: str):
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True,
        secure=os.environ.get('AUTH_COOKIE_INSECURE') != '1', samesite='lax', path='/')


async def start_session(conn, response: Response, user_id: int):
    token = secrets.token_urlsafe(32)
    await conn.execute('DELETE FROM auth_sessions WHERE expires_at<now()')
    await conn.execute('''INSERT INTO auth_sessions(token_hash,user_id,expires_at)
        VALUES($1,$2,now()+$3::integer*interval '1 day')''', token_hash(token), user_id, SESSION_DAYS)
    set_cookie(response, token)


def public_user(user):
    return {k: user[k] for k in ('id', 'email', 'role', 'approval', 'display_name') if k in user} | {'active': user.get('active', True)}


def require_password_mode():
    if auth_mode() != 'password':
        raise HTTPException(404, 'Password sign-in is not enabled')


class Credentials(BaseModel):
    email: str = Field(max_length=320, pattern=EMAIL_PATTERN)
    password: str = Field(min_length=1, max_length=128)

    @field_validator('email')
    @classmethod
    def normalized(cls, value):
        return value.strip().lower()


class Signup(Credentials):
    password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(max_length=128)
    phone: str = Field(max_length=20)
    display_name: str = Field(default='', max_length=100)
    setup_code: str = Field(default='', max_length=200)

    @field_validator('phone')
    @classmethod
    def phone_number(cls, value):
        value = re.sub(r'[\s()-]', '', value)
        if not PHONE_PATTERN.fullmatch(value):
            raise ValueError('Use an international number with country code, like +8801712345678')
        return value


@router.post('/auth/signup', status_code=201, dependencies=[Depends(require_password_mode)])
async def signup(body: Signup, request: Request, response: Response):
    enforce(client_ip(request), 'signup', 5)
    if body.password != body.confirm_password:
        raise HTTPException(422, 'Passwords do not match')
    owner_email = os.environ.get('OWNER_EMAIL', '').strip().lower()
    setup_code = os.environ.get('OWNER_SETUP_CODE', '')
    is_owner = bool(owner_email) and body.email == owner_email
    if is_owner and not (setup_code and secrets.compare_digest(body.setup_code.encode(), setup_code.encode())):
        raise HTTPException(403, 'The workspace owner account needs the correct owner setup code')
    password_hash = await asyncio.to_thread(hash_password, body.password)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
            existing = await conn.fetchrow('SELECT id,role,password_hash FROM team_users WHERE email=$1 FOR UPDATE', body.email)
            if is_owner:
                if existing and existing['role'] == 'owner' and existing['password_hash']:
                    raise HTTPException(409, 'An account with this email already exists. Sign in instead.')
                if existing and existing['role'] != 'owner':
                    raise HTTPException(409, 'This email already belongs to a member')
                if existing:
                    user_id = existing['id']
                    await conn.execute('''UPDATE team_users SET password_hash=$2,phone=$3,approval='approved',active=true,
                        suspended=false,approved_at=now(),display_name=coalesce(nullif($4,''),display_name) WHERE id=$1''',
                        user_id, password_hash, body.phone, body.display_name.strip())
                else:
                    if await conn.fetchval("SELECT 1 FROM team_users WHERE role='owner'"):
                        raise HTTPException(409, 'This workspace already has an owner')
                    user_id = await conn.fetchval('''INSERT INTO team_users(email,role,display_name,password_hash,phone,approval,approved_at)
                        VALUES($1,'owner',$2,$3,$4,'approved',now()) RETURNING id''', body.email, body.display_name.strip(), password_hash, body.phone)
                await conn.execute('UPDATE accounts SET owner_user_id=$1 WHERE owner_user_id IS NULL', user_id)
                approval = 'approved'
            else:
                if existing:
                    raise HTTPException(409, 'An account with this email already exists. Sign in instead.')
                user_id = await conn.fetchval('''INSERT INTO team_users(email,role,display_name,password_hash,phone,approval)
                    VALUES($1,'member',$2,$3,$4,'pending') RETURNING id''', body.email, body.display_name.strip(), password_hash, body.phone)
                approval = 'pending'
            await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)', body.email, f'signup:{approval}')
            await start_session(conn, response, user_id)
    return {'approval': approval}


@router.post('/auth/login', dependencies=[Depends(require_password_mode)])
async def login(body: Credentials, request: Request, response: Response):
    enforce(client_ip(request), 'login', 20)
    enforce(body.email, 'login_email', 10)
    pool = request.app.state.pool
    user = await pool.fetchrow('SELECT id,email,role,active,approval,display_name,password_hash FROM team_users WHERE email=$1', body.email)
    valid = await asyncio.to_thread(check_password, body.password, user['password_hash'] if user and user['password_hash'] else _DUMMY_HASH)
    if not user or not user['password_hash'] or not valid:
        raise HTTPException(401, 'Wrong email or password')
    async with pool.acquire() as conn:
        async with conn.transaction():
            await start_session(conn, response, user['id'])
    return {'principal': public_user(dict(user))}


@router.post('/auth/logout')
async def logout(request: Request, response: Response):
    token = session_token(request)
    pool = getattr(request.app.state, 'pool', None)
    if token and pool is not None:
        await pool.execute('DELETE FROM auth_sessions WHERE token_hash=$1', token_hash(token))
    response.delete_cookie(COOKIE, path='/')
    return {'signed_out': True}


@router.get('/auth/me', dependencies=[Depends(require_password_mode)])
async def me(request: Request):
    user = await session_user(request)
    if user is None:
        raise HTTPException(401, 'Not signed in')
    return {'principal': public_user(user)}


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(max_length=128)


@router.post('/auth/password', dependencies=[Depends(require_password_mode)])
async def change_password(body: PasswordChange, request: Request, response: Response):
    user = await session_user(request)
    if user is None:
        raise HTTPException(401, 'Not signed in')
    enforce(user['id'], 'password_change', 5)
    if body.new_password != body.confirm_password:
        raise HTTPException(422, 'Passwords do not match')
    pool = request.app.state.pool
    stored = await pool.fetchval('SELECT password_hash FROM team_users WHERE id=$1', user['id'])
    if not await asyncio.to_thread(check_password, body.current_password, stored):
        raise HTTPException(403, 'Current password is wrong')
    new_hash = await asyncio.to_thread(hash_password, body.new_password)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('UPDATE team_users SET password_hash=$2 WHERE id=$1', user['id'], new_hash)
            await conn.execute('DELETE FROM auth_sessions WHERE user_id=$1', user['id'])
            await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)', user['email'], 'password_changed')
            await start_session(conn, response, user['id'])
    return {'changed': True}


class SignOutOthers(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)


@router.post('/auth/logout-others', dependencies=[Depends(require_password_mode)])
async def logout_others(body: SignOutOthers, request: Request):
    user = await session_user(request)
    if user is None:
        raise HTTPException(401, 'Not signed in')
    if not user['active'] or user['approval'] != 'approved':
        raise HTTPException(403, 'Account approval required')
    enforce(user['id'], 'password_change', 5)
    pool = request.app.state.pool
    stored = await pool.fetchval('SELECT password_hash FROM team_users WHERE id=$1', user['id'])
    if not await asyncio.to_thread(check_password, body.current_password, stored):
        raise HTTPException(403, 'Current password is wrong')
    current = token_hash(session_token(request))
    async with pool.acquire() as conn, conn.transaction():
        # Serialize with password rotation and concurrent revocations by this user.
        valid = await conn.fetchval('''SELECT id FROM team_users WHERE id=$1 AND active
            AND approval='approved' AND NOT suspended AND password_hash=$2 FOR UPDATE''', user['id'], stored)
        if not valid or not await conn.fetchval('''SELECT 1 FROM auth_sessions
                WHERE user_id=$1 AND token_hash=$2 AND expires_at>now()''', user['id'], current):
            raise HTTPException(401, 'Session changed. Sign in again.')
        revoked = await conn.fetchval('''WITH removed AS (
            DELETE FROM auth_sessions WHERE user_id=$1 AND token_hash<>$2 RETURNING expires_at)
            SELECT count(*) FROM removed WHERE expires_at>now()''', user['id'], current)
        await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,'other_sessions_revoked')",user['email'])
    return {'revoked': revoked}
