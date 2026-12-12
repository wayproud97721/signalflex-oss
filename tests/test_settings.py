import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from signalflex.settings import OperationalSettings,update_settings,public_settings,defaults
from signalflex.secrets import encrypt,decrypt

@asynccontextmanager
async def context(value=None):
    yield value


def test_operational_secrets_encrypted_preserved_and_not_returned(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    monkeypatch.setenv('OWNER_EMAIL','owner@example.com')
    config=defaults()
    config['telegram']={'enabled':True,'bot_token':'123456:'+'A'*30,'chat_id':'-123'}
    config['heartbeat']={'enabled':True,'url':'https://monitor.example.com/private-secret'}
    conn=SimpleNamespace(fetchval=AsyncMock(return_value=encrypt(json.dumps(config))),execute=AsyncMock(),transaction=lambda:context())
    pool=SimpleNamespace(acquire=lambda:context(conn))
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool)))
    result=asyncio.run(update_settings(OperationalSettings(telegram={'enabled':True,'bot_token':'','chat_id':'-456'},policy={'retry_limit':5}),request))
    assert result['telegram']['token_configured'] and result['heartbeat']['url_configured']
    assert 'bot_token' not in result['telegram'] and 'url' not in result['heartbeat']
    assert result['email']['recipient']=='owner@example.com'
    encrypted=conn.execute.call_args_list[1].args[1]
    assert 'private-secret' not in encrypted and '123456' not in encrypted
    restored=json.loads(decrypt(encrypted))
    assert restored['telegram']['bot_token']==config['telegram']['bot_token']
    assert restored['policy']['retry_limit']==5
    assert conn.execute.call_args_list[-1].args==("INSERT INTO audit_events(actor,action) VALUES('owner','operational_settings_updated')",)

@pytest.mark.parametrize('body',[
    {'policy':{'retry_limit':0}}, {'policy':{'recovery_interval_seconds':1}},
    {'policy':{'backlog_threshold_seconds':3601}},
    {'heartbeat':{'url':'http://monitor.example.com/id'}},
    {'heartbeat':{'url':'https://127.0.0.1/id'}},
    {'heartbeat':{'url':'https://user:pass@monitor.example.com/id'}},
    {'email':{'from_address':'owner@example.com\r\nBcc: other@example.com'}},
    {'telegram':{'bot_token':'not-a-token'}},
])
def test_settings_reject_unsafe_configuration(body):
    with pytest.raises(ValidationError):
        OperationalSettings(**body)


def test_restore_disables_all_providers_until_explicit_owner_enable(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    config=defaults()
    config['telegram']={'enabled':True,'bot_token':'123456:'+'A'*30,'chat_id':'-123'}
    config['heartbeat']={'enabled':True,'url':'https://monitor.example.test/id'}
    encrypted=encrypt(json.dumps(config))
    async def fetchval(sql,*args):
        return 'true' if 'external_effects_suspended' in sql else encrypted
    conn=SimpleNamespace(fetchval=fetchval,execute=AsyncMock(),transaction=lambda:context())
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=SimpleNamespace(acquire=lambda:context(conn)))))
    # Saving a retry policy must never reactivate restored alert/monitor channels.
    result=asyncio.run(update_settings(OperationalSettings(policy={'retry_limit':7}),request))
    assert not result['telegram']['enabled'] and not result['heartbeat']['enabled']
    saved=json.loads(decrypt(conn.execute.call_args_list[1].args[1]))
    assert not any(saved[name]['enabled'] for name in ('telegram','email','heartbeat'))
    # Explicit owner enable can restore just that one provider.
    result=asyncio.run(update_settings(OperationalSettings(telegram={'enabled':True,'chat_id':'-123'}),request))
    assert result['telegram']['enabled'] and not result['heartbeat']['enabled']
