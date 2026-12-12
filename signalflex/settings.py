"""Owner-only operational configuration; credentials are write-only and encrypted."""
import json
import os
import ipaddress
import re
from urllib.parse import urlparse
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr, field_validator
from signalflex.secrets import decrypt, encrypt

router = APIRouter()

class TelegramSettings(BaseModel):
    enabled: bool = False
    bot_token: SecretStr | None = None
    chat_id: str = Field(default='',max_length=100)

    @field_validator('bot_token')
    @classmethod
    def valid_token(cls,value):
        if value and value.get_secret_value() and not re.fullmatch(r'[0-9]{5,20}:[A-Za-z0-9_-]{20,100}',value.get_secret_value()):
            raise ValueError('Invalid Telegram bot token format')
        return value

class EmailSettings(BaseModel):
    enabled: bool = False
    host: str = Field(default='',max_length=253,pattern=r'^[a-zA-Z0-9.-]*$')
    port: int = Field(default=465,ge=1,le=65535)
    username: str = Field(default='',max_length=320)
    password: SecretStr | None = None
    from_address: str = Field(default='',max_length=320)

    @field_validator('from_address','username')
    @classmethod
    def no_header_injection(cls,value):
        if '\r' in value or '\n' in value:
            raise ValueError('Newlines are not permitted')
        return value

class HeartbeatSettings(BaseModel):
    enabled: bool = False
    url: SecretStr | None = None

    @field_validator('url')
    @classmethod
    def https_only(cls,value):
        if value and value.get_secret_value():
            url = urlparse(value.get_secret_value())
            if url.scheme != 'https' or not url.hostname or url.username or url.password or url.fragment:
                raise ValueError('A valid HTTPS monitor URL without user credentials or fragment is required')
            if url.hostname.lower() == 'localhost' or '.' not in url.hostname:
                raise ValueError('Monitor must use a public host')
            try:
                address=ipaddress.ip_address(url.hostname)
            except ValueError:
                address=None
            if address is not None and not address.is_global:
                raise ValueError('Monitor must use a public host')
        return value

class PolicySettings(BaseModel):
    edit_reconciliation_window_hours: int = Field(default=24,ge=1,le=168)
    edit_reconciliation_interval_seconds: int = Field(default=30,ge=5,le=3600)
    retry_limit: int = Field(default=20,ge=1,le=50)
    recovery_interval_seconds: int = Field(default=5,ge=2,le=300)
    backlog_threshold_seconds: int = Field(default=60,ge=30,le=3600)
    delay_threshold_seconds: int = Field(default=30,ge=5,le=3600)
    chatter_cleanup_minutes: int = Field(default=360,ge=0,le=1440)  # 0 = keep chatter

class OperationalSettings(BaseModel):
    telegram: TelegramSettings | None = None
    email: EmailSettings | None = None
    heartbeat: HeartbeatSettings | None = None
    policy: PolicySettings | None = None


def defaults():
    token=os.getenv('ALERT_BOT_TOKEN',''); chat=os.getenv('ALERT_CHAT_ID','')
    host=os.getenv('SMTP_HOST',''); password=os.getenv('SMTP_PASSWORD','')
    username=os.getenv('SMTP_USER',''); sender=os.getenv('ALERT_EMAIL_FROM','')
    url=os.getenv('HEARTBEAT_URL','')
    return {'telegram':{'enabled':bool(token and chat),'bot_token':token,'chat_id':chat},
        'email':{'enabled':bool(host and password and username and sender),'host':host,
            'port':int(os.getenv('SMTP_PORT','465')),'username':username,'password':password,'from_address':sender},
        'heartbeat':{'enabled':bool(url),'url':url},'policy':PolicySettings().model_dump()}

async def operational_settings(pool):
    value=await pool.fetchval("SELECT value FROM app_settings WHERE key='operational_config'")
    config=json.loads(decrypt(value)) if value else defaults()
    policy = config['policy']
    if not policy.get('cleanup_age_explicit') and policy.get('chatter_cleanup_minutes', 60) == 60:
        policy['chatter_cleanup_minutes'] = 360
    if await pool.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'") == 'true':
        # An isolated restore must not contact production alert/monitor endpoints,
        # including providers supplied through environment defaults.
        for name in ('telegram','email','heartbeat'):
            config[name]['enabled']=False
    return config


def public_settings(config):
    result={name:dict(value) for name,value in config.items()}
    for name,key,flag in [('telegram','bot_token','token_configured'),('email','password','password_configured'),('heartbeat','url','url_configured')]:
        result[name][flag]=bool(result[name].pop(key,''))
    result['email']['recipient']=os.getenv('OWNER_EMAIL','')
    result['timezone']='Asia/Dhaka'
    result['retention']='Finished inputs and messages follow Storage & cleanup. Reporting totals are permanent.'
    return result

@router.get('/operational-settings')
async def get_settings(request:Request):
    return public_settings(await operational_settings(request.app.state.pool))

@router.put('/operational-settings')
async def update_settings(body:OperationalSettings,request:Request):
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241023)')
            config=await operational_settings(conn)
            for name in ('telegram','email','heartbeat','policy'):
                section=getattr(body,name)
                if section is None:
                    continue
                updates=section.model_dump()
                for key,value in updates.items():
                    if key in ('bot_token','password','url'):
                        if value is None or not value.get_secret_value():
                            continue
                        updates[key]=value.get_secret_value()
                updates={key:value for key,value in updates.items() if key not in ('bot_token','password','url') or isinstance(value,str)}
                config[name].update(updates)
                if name == 'policy':
                    config[name]['cleanup_age_explicit'] = True
            required={'telegram':('bot_token','chat_id'),'email':('host','username','password','from_address'),'heartbeat':('url',)}
            for name,keys in required.items():
                if config[name]['enabled'] and not all(config[name].get(key) for key in keys):
                    raise HTTPException(422,f'Complete {name} configuration before enabling')
            if config['email']['enabled'] and not os.getenv('OWNER_EMAIL'):
                raise HTTPException(422,'Owner email must be configured before enabling email alerts')
            await conn.execute("INSERT INTO app_settings(key,value) VALUES('operational_config',$1) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",encrypt(json.dumps(config)))
            # Persist the effective disabled defaults above. Only provider sections
            # explicitly enabled in this owner save may resume external effects.
            await conn.execute("DELETE FROM app_settings WHERE key='external_effects_suspended'")
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','operational_settings_updated')")
    return public_settings(config)
