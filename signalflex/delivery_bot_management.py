"""Owner actions on the dedicated delivery bot, with no arbitrary recipients."""
from signalflex.rate_limits import enforce
import json
from datetime import datetime,timezone
from fastapi import APIRouter,Depends,HTTPException,Request
from pydantic import BaseModel,Field,field_validator
from signalflex.auth import owner_authorize,require_owner
from signalflex.delivery_bot import delivery_bot_configuration,metadata,verified_identity,verify_destination,route_binding
from signalflex.bot_control import bot_request
from signalflex.secrets import encrypt

router=APIRouter(dependencies=[Depends(owner_authorize)])

class Name(BaseModel):
    name:str=Field(min_length=1,max_length=64)
    @field_validator('name')
    @classmethod
    def clean(cls,value):
        if not value.strip() or any(ord(c)<32 for c in value):raise ValueError('Invalid display name')
        return value.strip()

class Description(BaseModel):
    description:str=Field(max_length=512)

async def configured(pool):
    config=await delivery_bot_configuration(pool)
    if not config:raise HTTPException(409,'Configure the delivery bot first')
    return config

async def checked(config):
    identity=await verified_identity(config['token'])
    if identity['id']!=config['id']:raise HTTPException(409,'Delivery bot identity changed; configure it again')
    return identity

async def audit(pool,request,action):
    await pool.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',request.state.principal['email'],action)

@router.get('/setup/delivery-bot/status')
async def status(request:Request):
    require_owner(request)
    pool=request.app.state.pool
    config=await delivery_bot_configuration(pool)
    stats=await pool.fetchrow('''SELECT
        (SELECT max(delivered_at) FROM deliveries WHERE sender_type='bot' AND sender_id=$1 AND status='delivered') AS last_successful_delivery,
        (SELECT max(last_synced_at) FROM deliveries WHERE sender_type='bot' AND sender_id=$1 AND edit_status='synced') AS last_successful_edit,
        (SELECT last_error FROM deliveries WHERE sender_type='bot' AND sender_id=$1 AND last_error IS NOT NULL ORDER BY id DESC LIMIT 1) AS last_error,
        (SELECT e.last_error FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id WHERE d.sender_type='bot' AND d.sender_id=$1 AND e.last_error IS NOT NULL ORDER BY e.id DESC LIMIT 1) AS last_edit_error''',config['id'] if config else None)
    return {**metadata(config),'verified':False,**dict(stats)}

@router.post('/setup/delivery-bot/verify')
async def verify(request:Request):
    require_owner(request)
    pool=request.app.state.pool
    async with request.app.state.runtime.lifecycle_lock:
        config=await configured(pool)
        identity=await checked(config)
        destination=await pool.fetchval("SELECT value FROM app_settings WHERE key='destination'")
        raw_thread=await pool.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
        thread_id=int(raw_thread) if raw_thread else None
        if destination:await verify_destination(config,int(destination),thread_id)
        await audit(pool,request,'delivery_bot_verified')
    return {**metadata(identity),'verified':True,'checked_at':datetime.now(timezone.utc),
        'destination_permission':'verified' if destination else 'not_configured'}

@router.post('/setup/delivery-bot/test')
async def send_test(request:Request):
    require_owner(request)
    enforce(request.state.principal["email"], "delivery_bot_test", 3)
    pool=request.app.state.pool
    async with request.app.state.runtime.lifecycle_lock:
        config=await configured(pool)
        await checked(config)
        destination=await pool.fetchval("SELECT value FROM app_settings WHERE key='destination'")
        binding=await pool.fetchval("SELECT value FROM app_settings WHERE key='delivery_bot_destination_verified'")
        raw_thread=await pool.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
        thread_id=int(raw_thread) if raw_thread else None
        try:valid=destination and json.loads(binding or '{}')==route_binding(config['id'],int(destination),thread_id)
        except (ValueError,TypeError):valid=False
        if not valid:raise HTTPException(409,'Select and verify the bot destination before testing')
        await verify_destination(config,int(destination),thread_id)
        await audit(pool,request,'delivery_bot_test_requested')
        result=await bot_request(config['token'],'sendMessage',{'chat_id':int(destination),
            'text':'SignalFlex delivery bot connection test. No source signal is included.',
            **({'message_thread_id':thread_id} if thread_id is not None else {})})
        if not isinstance(result,dict) or result.get('from',{}).get('id')!=config['id'] or not result.get('message_id'):
            raise HTTPException(502,'Test result could not be confirmed; inspect the group before retrying')
        if thread_id is not None and result.get('message_thread_id')!=thread_id:
            raise HTTPException(502,'Test topic could not be confirmed; inspect the group before retrying')
        await audit(pool,request,'delivery_bot_test_confirmed')
    return {'sent':True,'message_id':result['message_id'],'bot_id':config['id']}

async def update_profile(request,method,payload,action):
    require_owner(request)
    pool=request.app.state.pool
    async with request.app.state.runtime.lifecycle_lock:
        config=await configured(pool)
        await checked(config)
        await bot_request(config['token'],method,payload)
        identity=await checked(config)
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("UPDATE app_settings SET value=$1 WHERE key='delivery_bot'",encrypt(json.dumps(identity)))
                await audit(conn,request,action)
    return {**metadata(identity),'verified':True}

@router.patch('/setup/delivery-bot/name')
async def rename(body:Name,request:Request):
    return await update_profile(request,'setMyName',{'name':body.name},'delivery_bot_name_updated')

@router.patch('/setup/delivery-bot/description')
async def description(body:Description,request:Request):
    return await update_profile(request,'setMyDescription',{'description':body.description},'delivery_bot_description_updated')
