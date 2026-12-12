import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
from signalflex.notifications import deliver_due


def setup(monkeypatch):
    monkeypatch.setenv('ALERT_BOT_TOKEN','sensitive-token')
    monkeypatch.setenv('ALERT_CHAT_ID','123')
    monkeypatch.delenv('SMTP_HOST',raising=False)
    return SimpleNamespace(fetchval=AsyncMock(return_value=None),execute=AsyncMock(),fetch=AsyncMock(return_value=[
        {'alert_id':7,'kind':'collector_error','phase':'active','severity':'critical','attempt_count':0,'details':'SECRET MESSAGE CONTENT'}]))


def test_notification_omits_message_content(monkeypatch):
    async def scenario():
        pool=setup(monkeypatch)
        response=httpx.Response(200,json={'ok':True},request=httpx.Request('POST','https://example.test'))
        http=SimpleNamespace(post=AsyncMock(return_value=response))
        await deliver_due(pool,http)
        payload=http.post.await_args.kwargs['json']
        assert 'SECRET' not in payload['text'] and '#7' in payload['text']
        assert 'sent_at=now()' in pool.execute.await_args.args[0]
    asyncio.run(scenario())


def test_notification_error_never_persists_token(monkeypatch):
    async def scenario():
        pool=setup(monkeypatch)
        http=SimpleNamespace(post=AsyncMock(side_effect=RuntimeError('https://api.telegram.org/botsensitive-token/sendMessage')))
        await deliver_due(pool,http)
        args=pool.execute.await_args.args
        assert args[4]=='RuntimeError'
        assert 'sensitive-token' not in str(args)
    asyncio.run(scenario())


def test_notification_honors_telegram_flood_wait(monkeypatch):
    async def scenario():
        pool=setup(monkeypatch)
        response=httpx.Response(429,json={'parameters':{'retry_after':7200}},request=httpx.Request('POST','https://example.test'))
        await deliver_due(pool,SimpleNamespace(post=AsyncMock(return_value=response)))
        assert pool.execute.await_args.args[5]==7200
    asyncio.run(scenario())


def test_saved_configuration_refreshes_and_disables_provider(monkeypatch):
    from signalflex import notifications
    from signalflex.settings import defaults
    async def scenario():
        pool=setup(monkeypatch)
        config=defaults()
        config['telegram'].update(bot_token='database-token',chat_id='456')
        getter=AsyncMock(return_value=config)
        monkeypatch.setattr(notifications,'operational_settings',getter)
        response=httpx.Response(200,json={'ok':True},request=httpx.Request('POST','https://example.test'))
        http=SimpleNamespace(post=AsyncMock(return_value=response))
        await deliver_due(pool,http)
        assert 'database-token' in http.post.await_args.args[0]
        assert http.post.await_args.kwargs['json']['chat_id']=='456'
        config['telegram']['enabled']=False
        await deliver_due(pool,http)
        assert getter.await_count==2 and http.post.await_count==1
    asyncio.run(scenario())


def test_smtp_configuration_requires_tls_before_credentials(monkeypatch):
    from unittest.mock import MagicMock
    from signalflex import notifications
    monkeypatch.setenv('OWNER_EMAIL','owner@example.test')
    smtp=MagicMock()
    factory=MagicMock()
    factory.return_value.__enter__.return_value=smtp
    monkeypatch.setattr(notifications.smtplib,'SMTP',factory)
    notifications.send_email('alert',{'host':'smtp.example.test','port':587,
        'username':'configured-user','password':'configured-password','from_address':'alert@example.test'})
    assert [call[0] for call in smtp.method_calls]==['starttls','login','send_message']
    smtp.login.assert_called_once_with('configured-user','configured-password')
    assert smtp.send_message.call_args.args[0]['To']=='owner@example.test'


def test_monitor_rejects_private_dns_before_request(monkeypatch):
    import pytest
    from signalflex.notifications import validate_monitor_host
    async def scenario():
        resolver=AsyncMock(return_value=[(2,1,6,'',('127.0.0.1',443))])
        monkeypatch.setattr(asyncio.get_running_loop(),'getaddrinfo',resolver)
        with pytest.raises(ValueError):
            await validate_monitor_host('https://monitor.example.test/private-key')
        resolver.return_value=[(2,1,6,'',('8.8.8.8',443))]
        await validate_monitor_host('https://monitor.example.test/private-key')
    asyncio.run(scenario())


import pytest
@pytest.mark.parametrize('url,address,host,sni,pinned',[
    ('https://monitor.example.test:8443/ping/secret?value=1','8.8.8.8','monitor.example.test:8443','monitor.example.test','https://8.8.8.8:8443/ping/secret?value=1'),
    ('https://monitor.example.test/ping','2606:4700:4700::1111','monitor.example.test','monitor.example.test','https://[2606:4700:4700::1111]/ping'),
    ('https://[2606:4700:4700::1111]:8443/ping','2606:4700:4700::1111','[2606:4700:4700::1111]:8443','2606:4700:4700::1111','https://[2606:4700:4700::1111]:8443/ping'),
])
def test_monitor_pins_ip_preserves_tls_identity_and_ignores_proxy(monkeypatch,url,address,host,sni,pinned):
    import ssl
    from signalflex import notifications
    original_client=httpx.AsyncClient
    observed={}
    class Client(original_client):
        def __init__(self,**kwargs):
            observed['config']=kwargs
            super().__init__(**kwargs)
            context=self._transport._pool._ssl_context
            assert context.verify_mode==ssl.CERT_REQUIRED and context.check_hostname
        async def get(self,target,**kwargs):
            observed.update(url=str(target),headers=kwargs['headers'],extensions=kwargs['extensions'])
            return httpx.Response(204,request=httpx.Request('GET',target))
    monkeypatch.setattr(notifications.httpx,'AsyncClient',Client)
    monkeypatch.setenv('HTTPS_PROXY','http://127.0.0.1:8080')
    async def scenario():
        resolver=AsyncMock(side_effect=[[(2,1,6,'',(address,443))],[(2,1,6,'',('127.0.0.1',443))]])
        monkeypatch.setattr(asyncio.get_running_loop(),'getaddrinfo',resolver)
        assert (await notifications.ping_monitor(url)).status_code==204
        assert resolver.await_count==1
    asyncio.run(scenario())
    assert observed['url']==pinned
    assert observed['headers']=={'Host':host}
    assert observed['extensions']=={'sni_hostname':sni}
    assert observed['config']['trust_env'] is False and observed['config']['follow_redirects'] is False


def test_monitor_mixed_public_private_dns_rejected_before_http(monkeypatch):
    from signalflex import notifications
    from unittest.mock import Mock
    factory=Mock()
    monkeypatch.setattr(notifications.httpx,'AsyncClient',factory)
    async def scenario():
        resolver=AsyncMock(return_value=[(2,1,6,'',('8.8.8.8',443)),(2,1,6,'',('10.0.0.1',443))])
        monkeypatch.setattr(asyncio.get_running_loop(),'getaddrinfo',resolver)
        with pytest.raises(ValueError):
            await notifications.ping_monitor('https://monitor.example.test/secret')
    asyncio.run(scenario())
    factory.assert_not_called()


def test_monitor_connect_failure_uses_next_vetted_ip_without_dns_retry(monkeypatch):
    from signalflex import notifications
    from unittest.mock import MagicMock
    client=MagicMock()
    factory=MagicMock(return_value=client)
    client.__aenter__.return_value=client
    client.get=AsyncMock(side_effect=[httpx.ConnectError('unreachable'),httpx.Response(204)])
    monkeypatch.setattr(notifications.httpx,'AsyncClient',factory)
    async def scenario():
        resolver=AsyncMock(return_value=[(10,1,6,'',('2606:4700:4700::1111',443)),(2,1,6,'',('8.8.8.8',443))])
        monkeypatch.setattr(asyncio.get_running_loop(),'getaddrinfo',resolver)
        assert (await notifications.ping_monitor('https://monitor.example.test/ping')).status_code==204
        assert resolver.await_count==1
        assert [str(call.args[0]) for call in client.get.await_args_list]==['https://[2606:4700:4700::1111]/ping','https://8.8.8.8/ping']
    asyncio.run(scenario())


def test_digest_groups_rows_and_hides_unsafe_details(monkeypatch):
    async def scenario():
        pool=setup(monkeypatch)
        pool.fetch=AsyncMock(return_value=[
            {'alert_id':1,'kind':'collector_error','phase':'active','severity':'critical','attempt_count':0,'details':{'account':'Collector A','reason':'SECRET TEXT'}},
            {'alert_id':2,'kind':'delivery_backlog','phase':'recovery','severity':'warning','attempt_count':0,'details':'{}'}])
        response=httpx.Response(200,json={'ok':True},request=httpx.Request('POST','https://example.test'))
        http=SimpleNamespace(post=AsyncMock(return_value=response))
        await deliver_due(pool,http)
        assert http.post.await_count==1
        text=http.post.await_args.kwargs['json']['text']
        assert '#1' in text and '#2' in text and 'account: Collector A' in text and 'SECRET' not in text
        assert 'CRITICAL' in text and 'RESOLVED' in text and 'Account disconnected' in text
        args=pool.execute.await_args.args
        assert 'sent_at=now()' in args[0] and args[2]==[1,2] and args[3]==['active','recovery']
    asyncio.run(scenario())


def test_channel_throttle_holds_second_message(monkeypatch):
    async def scenario():
        pool=setup(monkeypatch)
        response=httpx.Response(200,json={'ok':True},request=httpx.Request('POST','https://example.test'))
        http=SimpleNamespace(post=AsyncMock(return_value=response))
        state={}
        await deliver_due(pool,http,state)
        await deliver_due(pool,http,state)
        assert http.post.await_count==1
    asyncio.run(scenario())


def test_watchdog_alerts_once_on_outage_and_once_on_recovery(monkeypatch):
    from signalflex import watchdog
    from signalflex.settings import defaults
    async def scenario():
        config=defaults()
        config['telegram'].update(enabled=True,bot_token='t',chat_id='1')
        monkeypatch.setattr(watchdog,'operational_settings',AsyncMock(return_value=config))
        sent=[]
        async def fake_send(http,telegram,text):
            sent.append(text)
        monkeypatch.setattr(watchdog,'send_telegram',fake_send)
        up=[True]
        async def fetchval(*a):
            if not up[0]:
                raise OSError('down')
            return 1
        pool=SimpleNamespace(fetchval=fetchval,execute=AsyncMock())
        dog=watchdog.DatabaseWatchdog(pool,lambda:True,fail_after=3,http=object())
        await dog.step()
        up[0]=False
        for _ in range(6):
            await dog.step()
        assert len(sent)==1 and 'Database unreachable' in sent[0]
        up[0]=True
        await dog.step(); await dog.step()
        assert len(sent)==2 and 'RESOLVED' in sent[1]
        assert "'database_unreachable'" in pool.execute.await_args.args[0]
    asyncio.run(scenario())


def test_watchdog_standby_instance_stays_silent(monkeypatch):
    from signalflex import watchdog
    from signalflex.settings import defaults
    async def scenario():
        config=defaults()
        config['telegram'].update(enabled=True,bot_token='t',chat_id='1')
        monkeypatch.setattr(watchdog,'operational_settings',AsyncMock(return_value=config))
        send=AsyncMock()
        monkeypatch.setattr(watchdog,'send_telegram',send)
        up=[True]
        async def fetchval(*a):
            if not up[0]:
                raise OSError('down')
            return 1
        dog=watchdog.DatabaseWatchdog(SimpleNamespace(fetchval=fetchval,execute=AsyncMock()),lambda:False,http=object())
        await dog.step()
        up[0]=False
        for _ in range(5):
            await dog.step()
        send.assert_not_awaited()
    asyncio.run(scenario())
