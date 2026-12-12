import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncpg
import httpx
import pytest
from fastapi import HTTPException
from signalflex import bot_control as bot
from signalflex.settings import defaults


def request_with(config):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None))), config


def test_find_chat_lists_private_chats_only(monkeypatch):
    config = defaults(); config['telegram'].update(bot_token='123456:'+'X'*30)
    monkeypatch.setattr(bot, 'operational_settings', AsyncMock(return_value=config))
    monkeypatch.setattr(bot, 'bot_request', AsyncMock(return_value=[
        {'message': {'chat': {'id': 42, 'type': 'private', 'first_name': 'Alex', 'username': 'alex'}}},
        {'message': {'chat': {'id': -100, 'type': 'supergroup', 'title': 'Group'}}},
        {'message': {'chat': {'id': 42, 'type': 'private', 'first_name': 'Alex'}}}]))
    req, _ = request_with(config)
    result = asyncio.run(bot.find_chat(req))
    assert result == {'chats': [{'id': '42', 'name': 'Alex', 'username': None}]}


def test_email_test_hides_smtp_error_text(monkeypatch):
    from signalflex import notifications
    config = defaults(); config['email'].update(host='smtp.example.test', username='u', password='SECRET', from_address='a@example.test')
    monkeypatch.setenv('OWNER_EMAIL', 'owner@example.test')
    monkeypatch.setattr(bot, 'operational_settings', AsyncMock(return_value=config))
    def fail(*a):
        raise RuntimeError('535 auth failed for SECRET')
    monkeypatch.setattr(notifications, 'send_email', fail)
    req, _ = request_with(config)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(bot.email_test(req))
    assert exc.value.status_code == 502 and 'SECRET' not in exc.value.detail and 'RuntimeError' in exc.value.detail


def test_email_test_requires_saved_settings(monkeypatch):
    config = defaults()
    monkeypatch.setattr(bot, 'operational_settings', AsyncMock(return_value=config))
    req, _ = request_with(config)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(bot.email_test(req))
    assert exc.value.status_code == 409


def test_heartbeat_test_reports_failure_type_only(monkeypatch):
    from signalflex import notifications
    config = defaults(); config['heartbeat'].update(url='https://hc-ping.com/secret-uuid')
    monkeypatch.setattr(bot, 'operational_settings', AsyncMock(return_value=config))
    monkeypatch.setattr(notifications, 'ping_monitor', AsyncMock(side_effect=httpx.ConnectError('https://hc-ping.com/secret-uuid')))
    req, _ = request_with(config)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(bot.heartbeat_test(req))
    assert 'secret-uuid' not in exc.value.detail


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_channel_status_and_resolve_all(monkeypatch):
    from signalflex import management, settings
    async def scenario():
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
        try:
            config = defaults(); config['telegram'].update(enabled=True, bot_token='t', chat_id='1')
            monkeypatch.setattr(settings, 'operational_settings', AsyncMock(return_value=config))
            monkeypatch.setattr(management, 'require_owner', lambda request: None)
            req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool)))
            aid = await pool.fetchval("INSERT INTO alerts(kind) VALUES('collector_error') RETURNING id")
            await pool.execute("INSERT INTO alert_notifications(alert_id,channel,sent_at) VALUES($1,'telegram',now())", aid)
            rows = await management.alerts(req)
            assert any(r['id'] == aid and 'Account disconnected' in r['title'] for r in rows)
            status = await management.alert_channels(req)
            assert status['telegram']['enabled'] and status['telegram']['last_sent_at'] and not status['email']['enabled']
            assert status['open'] >= 1
            result = await management.resolve_all_alerts(req)
            assert result['resolved'] >= 1
            assert await pool.fetchval('SELECT count(*) FROM alerts WHERE resolved_at IS NULL') == 0
        finally:
            await pool.close()
    asyncio.run(scenario())
