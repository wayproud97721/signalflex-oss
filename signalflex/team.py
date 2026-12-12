"""Owner-issued, email-bound, expiring single-use team invitations."""
from signalflex.rate_limits import enforce
import hashlib
import asyncio
import secrets
from typing import Literal
from fastapi import APIRouter,Depends,Request,HTTPException
from pydantic import BaseModel,Field,field_validator
from signalflex.auth import authorize,identity_email,require_owner

router=APIRouter()
class Invite(BaseModel):
    display_name:str=Field(default='',max_length=100)
    account_ids:list[int]=Field(default_factory=list,max_length=100)
    email:str=Field(max_length=320,pattern=r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
    role:Literal['manager','member']='member'
    expires_hours:int=Field(default=24,ge=1,le=168)
    @field_validator('email')
    @classmethod
    def normalized(cls,value): return value.lower()
class Accept(BaseModel):
    token:str=Field(min_length=32,max_length=200)
class Role(BaseModel):
    role:Literal['manager','member']
class AccessStatus(BaseModel):
    active:bool

@router.patch('/team/users/{user_id}/status',dependencies=[Depends(authorize)])
async def access_status(user_id:int,body:AccessStatus,request:Request):
    require_owner(request)
    async with request.app.state.runtime.lifecycle_lock:
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
                user=await conn.fetchrow('SELECT role,active,suspended FROM team_users WHERE id=$1 FOR UPDATE',user_id)
                if not user:raise HTTPException(404,'Member not found')
                if user['role']=='owner':raise HTTPException(403,'Owner access cannot be changed')
                if not user['active'] and not user['suspended']:raise HTTPException(409,'Revoked access requires a new invitation')
                if body.active and not user['suspended']:raise HTTPException(409,'Revoked access requires a new invitation')
                await conn.execute('UPDATE team_users SET active=$2,suspended=$3 WHERE id=$1',user_id,body.active,not body.active)
                if not body.active:
                    await conn.execute('UPDATE accounts SET enabled=false WHERE owner_user_id=$1',user_id)
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'team_access:{user_id}:{body.active}')
        if not body.active:
            await request.app.state.runtime.drain_paused()
            service=request.app.state.onboarding
            async with service.lock:
                rows=await request.app.state.pool.fetch('SELECT id FROM accounts WHERE owner_user_id=$1',user_id)
                for row in rows:
                    pending=service.pending.pop(row['id'],None)
                    if pending:await pending['client'].disconnect()
    return {'active':body.active,'suspended':not body.active}

@router.get('/team',dependencies=[Depends(authorize)])
async def list_team(request:Request):
    require_owner(request)
    p=request.app.state.pool
    return {'users':[dict(r) for r in await p.fetch('SELECT id,email,role,active,created_at,display_name,last_active_at,suspended,approval,phone,approved_at FROM team_users ORDER BY id')],
        'invites':[dict(r) for r in await p.fetch('SELECT id,email,role,expires_at,consumed_at,revoked_at,display_name,account_ids FROM team_invites ORDER BY id DESC')],
        'assignments':[dict(r) for r in await p.fetch('SELECT user_id,account_id FROM account_assignments')]}

@router.post('/team/invites',dependencies=[Depends(authorize)],status_code=201)
async def invite(body:Invite,request:Request):
    require_owner(request)
    token=secrets.token_urlsafe(32)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
            user=await conn.fetchrow('SELECT role,active FROM team_users WHERE email=$1',body.email)
            if user and (user['active'] or user['role']=='owner'):
                raise HTTPException(409,'This user already has active membership')
            if body.account_ids:
                if body.role!='manager':raise HTTPException(422,'Only managers may receive shared account assignments')
                existing=await conn.fetch('SELECT id FROM accounts WHERE id=ANY($1::bigint[]) AND archived_at IS NULL',body.account_ids)
                if {r['id'] for r in existing}!=set(body.account_ids):raise HTTPException(422,'One or more assigned accounts are unavailable')
            await conn.execute('UPDATE team_invites SET revoked_at=now() WHERE email=$1 AND consumed_at IS NULL AND revoked_at IS NULL',body.email)
            row=await conn.fetchrow('''INSERT INTO team_invites(email,role,token_hash,expires_at,created_by,display_name,account_ids)
                VALUES($1,$2,$3,now()+$4::integer*interval '1 hour',$5,$6,$7) RETURNING id,email,role,expires_at''',
                body.email,body.role,hashlib.sha256(token.encode()).hexdigest(),body.expires_hours,request.state.principal['id'],body.display_name.strip(),list(set(body.account_ids)))
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f"team_invited:{row['id']}")
    return {**dict(row),'token':token}

@router.post('/team/accept')
async def accept(body:Accept,request:Request):
    email=await identity_email(request)
    enforce(email, "invite_accept", 10)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
            invitation=await conn.fetchrow('''SELECT * FROM team_invites WHERE token_hash=$1 AND email=$2
                AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at>now() FOR UPDATE''',hashlib.sha256(body.token.encode()).hexdigest(),email)
            if not invitation:
                raise HTTPException(403,'Invalid, expired or already used invitation for this identity')
            user=await conn.fetchrow("SELECT id,role,active FROM team_users WHERE email=$1 FOR UPDATE",email)
            if user and (user['role']=='owner' or user['active']):
                raise HTTPException(409,'Membership already active')
            row=await conn.fetchrow('''INSERT INTO team_users(email,role,display_name) VALUES($1,$2,$3)
                ON CONFLICT(email) DO UPDATE SET role=EXCLUDED.role,active=true,suspended=false,approval='approved',approved_at=now(),display_name=coalesce(nullif(EXCLUDED.display_name,''),team_users.display_name) RETURNING id,email,role''',email,invitation['role'],invitation['display_name'])
            if invitation['role']=='manager':
                await conn.execute('INSERT INTO account_assignments(user_id,account_id) SELECT $1,id FROM accounts WHERE id=ANY($2::bigint[]) AND archived_at IS NULL ON CONFLICT DO NOTHING',row['id'],invitation['account_ids'])
            await conn.execute('UPDATE team_invites SET consumed_at=now() WHERE id=$1',invitation['id'])
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,'team_invite_accepted')",email)
    return {'principal':dict(row)}

@router.delete('/team/invites/{invite_id}',dependencies=[Depends(authorize)])
async def revoke_invite(invite_id:int,request:Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('UPDATE team_invites SET revoked_at=now() WHERE id=$1 AND consumed_at IS NULL',invite_id)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'invite_revoked:{invite_id}')
    return {'revoked':True}

async def change_user(request,user_id,role=None):
    require_owner(request)
    async with request.app.state.runtime.lifecycle_lock:
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
                row=await conn.fetchrow('SELECT role FROM team_users WHERE id=$1 FOR UPDATE',user_id)
                if not row: raise HTTPException(404,'User not found')
                if row['role']=='owner': raise HTTPException(403,'Owner membership cannot be changed')
                if role:
                    await conn.execute('UPDATE team_users SET role=$2 WHERE id=$1',user_id,role)
                    if role=='member':
                        await conn.execute('DELETE FROM account_assignments WHERE user_id=$1',user_id)
                else:
                    await conn.execute('UPDATE team_users SET active=false,suspended=false WHERE id=$1',user_id)
                    await conn.execute('DELETE FROM account_assignments WHERE user_id=$1',user_id)
                    await conn.execute('UPDATE accounts SET enabled=false WHERE owner_user_id=$1',user_id)
                    await conn.execute('UPDATE team_invites SET revoked_at=now() WHERE email=(SELECT email FROM team_users WHERE id=$1) AND consumed_at IS NULL',user_id)
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'team_user_changed:{user_id}:{role or "revoked"}')
        if role is None:
            await request.app.state.runtime.drain_paused()
            service=request.app.state.onboarding
            async with service.lock:
                async with request.app.state.pool.acquire() as conn:
                    async with conn.transaction():
                        await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
                        # A later accepted invitation is a new membership. Never
                        # erase its sessions if reactivation won this lock race.
                        active=await conn.fetchval('SELECT active FROM team_users WHERE id=$1 FOR UPDATE',user_id)
                        if active is False:
                            ids=await conn.fetch('SELECT id FROM accounts WHERE owner_user_id=$1',user_id)
                            await conn.execute('DELETE FROM account_sessions WHERE account_id IN (SELECT id FROM accounts WHERE owner_user_id=$1)',user_id)
                            await conn.execute("""DELETE FROM app_settings WHERE key IN ('destination','delivery_account')
                                AND EXISTS(SELECT 1 FROM app_settings s JOIN accounts a ON a.id::text=s.value
                                WHERE s.key='delivery_account' AND a.owner_user_id=$1)""",user_id)
                            for row in ids:
                                item=service.pending.pop(row['id'],None)
                                if item:
                                    await item['client'].disconnect()
    return {'updated':True}

@router.patch('/team/users/{user_id}',dependencies=[Depends(authorize)])
async def role_change(user_id:int,body:Role,request:Request): return await change_user(request,user_id,body.role)
@router.delete('/team/users/{user_id}',dependencies=[Depends(authorize)])
async def revoke_user(user_id:int,request:Request): return await change_user(request,user_id)

class PermanentDelete(BaseModel):
    confirm:Literal[True]

@router.post('/team/users/{user_id}/delete',dependencies=[Depends(authorize)])
async def delete_user(user_id:int,body:PermanentDelete,request:Request):
    """Remove a member for good. Their access is revoked first (logins removed,
    accounts paused), then their accounts move to the owner's Archive, where
    the owner can restore or permanently delete them, and the member record,
    assignments and invitations are deleted from the database."""
    require_owner(request)
    await change_user(request,user_id)
    async with request.app.state.runtime.lifecycle_lock:
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
                user=await conn.fetchrow('SELECT id,email,role,active FROM team_users WHERE id=$1 FOR UPDATE',user_id)
                if not user:raise HTTPException(404,'Member not found')
                if user['role']=='owner':raise HTTPException(403,'The owner cannot be deleted')
                if user['active']:raise HTTPException(409,'This member was invited again while deleting. Try again.')
                owner_id=await conn.fetchval("SELECT id FROM team_users WHERE role='owner'")
                if owner_id is None:raise HTTPException(409,'No workspace owner record to receive the accounts')
                accounts=await conn.fetch('UPDATE accounts SET owner_user_id=$2,enabled=false,archived_at=coalesce(archived_at,now()) WHERE owner_user_id=$1 RETURNING id',user_id,owner_id)
                await conn.execute('DELETE FROM account_assignments WHERE user_id=$1',user_id)
                await conn.execute('DELETE FROM team_invites WHERE email=$1',user['email'])
                await conn.execute('UPDATE team_invites SET created_by=$2 WHERE created_by=$1',user_id,owner_id)
                await conn.execute('DELETE FROM team_users WHERE id=$1',user_id)
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'team_user_deleted:{user_id}:{len(accounts)}_accounts_archived')
    return {'deleted':True,'accounts_archived':len(accounts)}

@router.put('/team/users/{user_id}/accounts/{account_id}',dependencies=[Depends(authorize)])
async def assign(user_id:int,account_id:int,request:Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
            if not await conn.fetchval("SELECT id FROM team_users WHERE id=$1 AND active AND role='manager'",user_id):
                raise HTTPException(409,'Only an active manager can receive account assignments')
            if not await conn.fetchval('SELECT id FROM accounts WHERE id=$1 AND archived_at IS NULL',account_id):
                raise HTTPException(404,'Account not found')
            await conn.execute('INSERT INTO account_assignments(user_id,account_id) VALUES($1,$2) ON CONFLICT DO NOTHING',user_id,account_id)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'account_assigned:{user_id}:{account_id}')
    return {'assigned':True}

@router.delete('/team/users/{user_id}/accounts/{account_id}',dependencies=[Depends(authorize)])
async def unassign(user_id:int,account_id:int,request:Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('DELETE FROM account_assignments WHERE user_id=$1 AND account_id=$2',user_id,account_id)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'account_unassigned:{user_id}:{account_id}')
    return {'assigned':False}


class Approval(BaseModel):
    approve:bool

@router.post('/team/users/{user_id}/approval',dependencies=[Depends(authorize)])
async def approval(user_id:int,body:Approval,request:Request):
    """Approve or reject a self-registered member. Approved members get their
    own empty workspace: they only ever see accounts and sources they add."""
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241024)')
            user=await conn.fetchrow('SELECT role,approval FROM team_users WHERE id=$1 FOR UPDATE',user_id)
            if not user:raise HTTPException(404,'Member not found')
            if user['role']=='owner':raise HTTPException(403,'Owner access cannot be changed')
            if body.approve:
                await conn.execute("""UPDATE team_users SET approval='approved',active=true,suspended=false,
                    approved_at=now(),approved_by=$2 WHERE id=$1""",user_id,request.state.principal['id'])
            else:
                await conn.execute("UPDATE team_users SET approval='rejected',approved_at=NULL,approved_by=NULL WHERE id=$1",user_id)
                await conn.execute('DELETE FROM auth_sessions WHERE user_id=$1',user_id)
                await conn.execute('UPDATE accounts SET enabled=false WHERE owner_user_id=$1',user_id)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],
                f"team_approval:{user_id}:{'approved' if body.approve else 'rejected'}")
    return {'approval':'approved' if body.approve else 'rejected'}
