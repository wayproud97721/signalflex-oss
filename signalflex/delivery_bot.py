"""Dedicated delivery bot; never reuse the operational alert token."""
import json
import re
from fastapi import HTTPException
from pydantic import BaseModel, SecretStr, field_validator
from signalflex.secrets import decrypt
from signalflex.bot_control import bot_request

class DeliveryBotInput(BaseModel):
    token: SecretStr
    @field_validator('token')
    @classmethod
    def valid_token(cls,value):
        if not re.fullmatch(r'[0-9]{5,20}:[A-Za-z0-9_-]{20,100}',value.get_secret_value()):
            raise ValueError('Invalid bot token format')
        return value

async def delivery_bot_configuration(pool):
    value=await pool.fetchval("SELECT value FROM app_settings WHERE key='delivery_bot'")
    return json.loads(decrypt(value)) if value else None

def metadata(config):
    return {'configured':bool(config),'id':config.get('id') if config else None,
        'username':config.get('username') if config else None,'name':config.get('name') if config else None}

async def verified_identity(token):
    me=await bot_request(token,'getMe')
    if not isinstance(me,dict) or me.get('is_bot') is not True or not isinstance(me.get('id'),int):
        raise HTTPException(422,'A valid Telegram bot is required')
    return {'token':token,'id':me['id'],'username':me.get('username'),'name':me.get('first_name','')}

def route_binding(bot_id, peer_id, thread_id=None):
    result={'bot_id':bot_id,'peer_id':peer_id}
    if thread_id is not None:result['thread_id']=thread_id
    return result

async def verify_destination(config,peer_id,thread_id=None,*,closed=False):
    if not config:
        raise HTTPException(409,'Configure a delivery bot first')
    identity=await verified_identity(config['token'])
    if identity['id']!=config['id']:
        raise HTTPException(409,'Delivery bot identity changed; configure it again')
    chat=await bot_request(config['token'],'getChat',{'chat_id':peer_id})
    if chat.get('id')!=peer_id or chat.get('type') not in ('group','supergroup') or chat.get('username') or chat.get('active_usernames'):
        raise HTTPException(422,'Delivery destination must be a private group')
    if thread_id is not None and (isinstance(thread_id,bool) or not isinstance(thread_id,int) or thread_id<=0 or not chat.get('is_forum')):
        raise HTTPException(422,'Select a valid topic in the private forum group')
    if chat.get('is_forum') and thread_id is None:
        raise HTTPException(422,'Select a destination topic for this forum group')
    member=await bot_request(config['token'],'getChatMember',{'chat_id':peer_id,'user_id':config['id']})
    status=member.get('status')
    if closed and not (status in ('creator','administrator') and member.get('can_manage_topics')):
        raise HTTPException(422,'A closed topic requires a delivery bot with Manage Topics permission')
    if status in ('creator','administrator'):
        return
    if status not in ('member','restricted') or (status=='restricted' and not member.get('is_member')):
        raise HTTPException(422,'Add the delivery bot to the selected private group')
    permissions=member if status=='restricted' else chat.get('permissions',{})
    if not all(permissions.get(name) is True for name in ('can_send_messages','can_send_documents','can_send_photos')):
        raise HTTPException(422,'Allow the delivery bot to send text, documents and photos')

async def retire_pending(conn):
    await conn.execute("UPDATE deliveries SET status='failed',last_error='Configuration changed; automatic replay prohibited' WHERE status IN ('pending','failed')")
