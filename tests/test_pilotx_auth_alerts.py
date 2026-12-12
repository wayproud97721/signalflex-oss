"""S6: auth failures (401/403) are terminal, counted, and alert once per
streak; transient failures (429/5xx/network) retry only up to a hard cap."""
import asyncio
from datetime import UTC, datetime
import secrets
from unittest.mock import AsyncMock

import httpx
import pytest

from signalflex import pilotx_webhook as exporter


def row(identity='first'):
    return dict(source_id='fixture', title='Fixture', message_id=identity, revision=1,
                posted_at=datetime.now(UTC), text='synthetic', media_reference=None)


def client_returning(status):
    transport = httpx.MockTransport(lambda request: httpx.Response(status))
    return httpx.AsyncClient(transport=transport)


def execute_sql(conn):
    return [str(call.args[0]) for call in conn.execute.call_args_list]


@pytest.mark.parametrize('status', [401, 403])
def test_auth_failure_is_terminal_and_never_retried(status):
    conn = AsyncMock()
    conn.fetchval.return_value = 1  # consecutive-auth-failure counter
    async def run():
        async with client_returning(status) as client:
            return await exporter.deliver(conn, client, 'https://example.invalid',
                                          secrets.token_bytes(32), row(), restricted=False)
    assert asyncio.run(run()) is False
    statements = execute_sql(conn)
    assert any('receiver_auth_failed' in sql and "'failed'" in sql for sql in statements)
    # The retry insert is the only statement that manages attempt_count/backoff.
    assert not any('attempt_count' in sql for sql in statements)
    assert not any('pilotx_export_auth_failed' in sql for sql in statements)


def test_five_consecutive_401s_raise_exactly_one_auth_alert():
    conn = AsyncMock()
    conn.fetchval = AsyncMock(side_effect=[1, 2, 3, 4, 5])
    async def run():
        async with client_returning(401) as client:
            for _ in range(5):
                assert await exporter.deliver(conn, client, 'https://example.invalid',
                                              secrets.token_bytes(32), row(),
                                              restricted=False) is False
    asyncio.run(run())
    alerts = [sql for sql in execute_sql(conn) if 'pilotx_export_auth_failed' in sql]
    assert len(alerts) == 1
    assert 'receiver_auth_failed' in alerts[0]
    # The alert carries no message text and no secret material.
    assert 'synthetic' not in alerts[0]


def test_auth_alert_repeats_only_after_a_new_streak():
    conn = AsyncMock()
    conn.fetchval = AsyncMock(side_effect=[4, 5, 6, 7])
    async def run():
        async with client_returning(403) as client:
            for _ in range(4):
                await exporter.deliver(conn, client, 'https://example.invalid',
                                       secrets.token_bytes(32), row(), restricted=False)
    asyncio.run(run())
    alerts = [sql for sql in execute_sql(conn) if 'pilotx_export_auth_failed' in sql]
    assert len(alerts) == 1


def test_success_resets_the_auth_failure_streak():
    conn = AsyncMock()
    async def run():
        async with client_returning(202) as client:
            return await exporter.deliver(conn, client, 'https://example.invalid',
                                          secrets.token_bytes(32), row(), restricted=False)
    assert asyncio.run(run()) is True
    statements = execute_sql(conn)
    assert any(exporter.AUTH_FAILURE_SETTING in sql and "'0'" in sql
               for sql in statements)


def test_transient_failure_below_cap_still_retries():
    conn = AsyncMock()
    conn.fetchval.return_value = 0  # attempts so far
    async def run():
        async with client_returning(503) as client:
            return await exporter.deliver(conn, client, 'https://example.invalid',
                                          secrets.token_bytes(32), row(), restricted=False)
    assert asyncio.run(run()) is False
    statements = execute_sql(conn)
    assert any('least(300' in sql and "'retry'" in sql for sql in statements)


def test_transient_failure_at_cap_becomes_terminal_with_alert():
    conn = AsyncMock()
    conn.fetchval.return_value = exporter.max_delivery_attempts() - 1
    async def run():
        async with client_returning(503) as client:
            return await exporter.deliver(conn, client, 'https://example.invalid',
                                          secrets.token_bytes(32), row(), restricted=False)
    assert asyncio.run(run()) is False
    statements = execute_sql(conn)
    assert not any('least(300' in sql for sql in statements)
    assert any('retry_exhausted' in sql and 'pilotx_export_failed' in sql
               for sql in statements)


@pytest.mark.parametrize('status', [401, 403])
def test_export_once_auth_failure_records_no_retry(monkeypatch, status):
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn = AsyncMock()
    conn.fetchval = AsyncMock(side_effect=['false', 1])
    conn.fetch.return_value = [row()]
    async def run():
        async with client_returning(status) as client:
            return await exporter.export_once(conn, client, 'https://example.invalid',
                                              secrets.token_bytes(32))
    assert asyncio.run(run()) == 0
    statements = execute_sql(conn)
    assert any('receiver_auth_failed' in sql for sql in statements)
    assert not any('attempt_count' in sql for sql in statements)


def test_restricted_auth_failure_uses_ai_receipts_table(monkeypatch):
    from tests.test_pilotx_enrichment import job
    monkeypatch.setenv('PILOTX_WEBHOOK_ENABLED', 'true')
    conn = AsyncMock()
    conn.fetchval = AsyncMock(side_effect=['false', 1])
    conn.fetch.return_value = [job()]
    conn.fetchrow.return_value = {'wire_message_id': 'opaque'}
    async def run():
        async with client_returning(401) as client:
            return await exporter.export_restricted_once(
                conn, client, 'https://example.invalid', secrets.token_bytes(32))
    assert asyncio.run(run()) == 0
    statements = execute_sql(conn)
    assert any('pilotx_ai_export_receipts' in sql and 'receiver_auth_failed' in sql
               for sql in statements)
    assert not any('attempt_count' in sql for sql in statements)
