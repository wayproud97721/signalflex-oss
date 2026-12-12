import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from pydantic import ValidationError
from signalflex import bot_control as bot
from signalflex.settings import defaults
from signalflex.secrets import encrypt, decrypt


@asynccontextmanager
async def context(value=None):
    yield value


def mock_http(monkeypatch, response=None, error=None):
    post = AsyncMock(return_value=response, side_effect=error)
    monkeypatch.setattr(bot.httpx, 'AsyncClient', lambda **kw: context(SimpleNamespace(post=post)))
    return post


def test_verify_returns_identity_without_credentials(monkeypatch):
    token = '123456:'+'X'*30
    post = mock_http(monkeypatch, httpx.Response(200, json={'ok': True, 'result':
        {'id': 123456, 'is_bot': True, 'first_name': 'SignalFlex', 'username': 'signal_bot'}}))
    result = asyncio.run(bot.identity({'bot_token':token, 'enabled':False, 'chat_id':'-123'}))
    assert result == {'configured':True, 'enabled':False, 'chat_configured':True,
                      'verified':True, 'id':123456, 'username':'signal_bot', 'name':'SignalFlex'}
    assert token not in json.dumps(result)
    assert post.call_args.args[0].endswith('/getMe')


@pytest.mark.parametrize('status,data,expected', [
    (401, {'ok':False,'description':'SECRET'}, 400),
    (429, {'ok':False,'parameters':{'retry_after':123}}, 429),
])
def test_telegram_error_is_redacted(monkeypatch,status,data,expected):
    mock_http(monkeypatch,httpx.Response(status,json=data))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(bot.bot_request('SECRET','getMe'))
    assert exc.value.status_code == expected
    assert 'SECRET' not in exc.value.detail
    if expected == 429:
        assert exc.value.headers['Retry-After']=='123'


def test_timeout_does_not_reveal_token_or_retry_external_action(monkeypatch):
    post=mock_http(monkeypatch,error=httpx.ReadTimeout('https://api.telegram.org/botSECRET/sendMessage'))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(bot.bot_request('SECRET','sendMessage'))
    assert exc.value.status_code==502 and 'SECRET' not in exc.value.detail
    assert post.await_count==1


def test_disconnect_clears_encrypted_secret_and_disables(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
    config=defaults(); config['telegram']={'enabled':True,'bot_token':'SECRET','chat_id':'-123'}
    conn=SimpleNamespace(fetchval=AsyncMock(return_value=encrypt(json.dumps(config))),
                         execute=AsyncMock(),transaction=lambda:context())
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=SimpleNamespace(acquire=lambda:context(conn)))))
    result=asyncio.run(bot.disconnect(request))
    saved=json.loads(decrypt(conn.execute.call_args_list[1].args[1]))
    assert saved['telegram']=={'enabled':False,'bot_token':'','chat_id':''}
    assert result=={'configured':False,'enabled':False,'chat_configured':False,'verified':False}
    assert 'alert_bot_disconnected' in conn.execute.call_args_list[-1].args[0]


def test_rename_uses_supported_method_then_refreshes_identity(monkeypatch):
    config={'enabled':False,'bot_token':'SECRET','chat_id':'-123'}
    monkeypatch.setattr(bot,'operational_settings',AsyncMock(return_value={'telegram':config}))
    call=AsyncMock(side_effect=[True,{'id':9,'is_bot':True,'first_name':'New name','username':'test_bot'}])
    monkeypatch.setattr(bot,'bot_request',call)
    conn=SimpleNamespace(execute=AsyncMock(),transaction=lambda:context())
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=SimpleNamespace(acquire=lambda:context(conn)))))
    result=asyncio.run(bot.rename(bot.BotName(name='New name'),request))
    assert call.call_args_list[0].args==('SECRET','setMyName',{'name':'New name'})
    assert call.call_args_list[1].args==('SECRET','getMe')
    assert result['name']=='New name' and result['verified']
    assert 'alert_bot_name_updated' in conn.execute.call_args_list[-1].args[0]


def test_test_message_sends_only_fixed_notice_to_configured_chat(monkeypatch):
    monkeypatch.setattr(bot,'operational_settings',AsyncMock(return_value={
        'telegram':{'enabled':False,'bot_token':'SECRET','chat_id':'-456'}}))
    call=AsyncMock(return_value={'message_id':99})
    monkeypatch.setattr(bot,'bot_request',call)
    request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=object())))
    assert asyncio.run(bot.test_message(request))=={'sent':True,'message_id':99}
    assert call.call_args.args[1]=='sendMessage'
    assert call.call_args.args[2]['chat_id']=='-456'
    assert 'SignalFlex connection test' in call.call_args.args[2]['text']


@pytest.mark.parametrize('name',['','  ','x'*65,'hello\nworld'])
def test_invalid_display_name(name):
    with pytest.raises(ValidationError):
        bot.BotName(name=name)
