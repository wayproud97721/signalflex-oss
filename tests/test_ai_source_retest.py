import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from telethon.tl.types import PeerChannel
from signalflex import ai_source_retest as retest, ai_standardized
from test_ai_standardized_delivery import database, RecordingBot, IMAGE

pytestmark = pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Dedicated PostgreSQL required")


def test_source_retest_is_fresh_idempotent_and_keeps_live_identity(monkeypatch):
    async def run():
        async with database(monkeypatch) as (pool, tag):
            source_id = await pool.fetchval("INSERT INTO sources(title,telegram_peer_id,enabled,copying_restricted) VALUES($1,-1000123456789,false,true) RETURNING id", tag)
            source = {'id': source_id, 'title': tag, 'label': 'collector', 'telegram_peer_id': -1000123456789}
            m = SimpleNamespace(id=42, peer_id=PeerChannel(123456789), message='XAUUSD 1M',
                date=datetime(2026, 12, 1, tzinfo=timezone.utc), grouped_id=None, photo=True)
            client = SimpleNamespace(get_messages=AsyncMock(return_value=m))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool,
                runtime=SimpleNamespace(clients={'collector': client}, verify_ownership=AsyncMock()), ai_wake=asyncio.Event())),
                state=SimpleNamespace(principal={'id': None}))
            monkeypatch.setattr(retest.ai_analysis, 'enabled_sources', AsyncMock(return_value=[source]))
            monkeypatch.setattr(retest.ai_analysis, 'image_of', AsyncMock(return_value=(IMAGE, 'image/png')))
            monkeypatch.setattr(retest.ai_engine, 'ai_settings', AsyncMock(return_value={'enabled': True, 'standardized_output': True}))
            try:
                key = uuid4()
                result = await retest.retest(request, source_id, 42, key, True)
                again = await retest.retest(request, source_id, 42, key, True)
                assert result['id'] == again['id'] and again['status'] == 'already_queued'
                assert client.get_messages.await_count == 1
                row = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', result['id'])
                assert row['input_text'] == m.message and bytes(row['image']) == IMAGE
                assert row['posted_at'] == m.date and row['source_message_ids'] == [42]
                assert row['telegram_message_id'] is None and row['output_text'] is None
                assert row['status'] == 'queued' and row['root_job_id'] == row['id']
                assert not await pool.fetchval('SELECT count(*) FROM ai_source_checkpoints WHERE source_id=$1', source_id)
                bot = RecordingBot()
                assert await ai_standardized.original_next(pool, lambda _: bot)
                assert bot.calls[0][1].startswith('TEST —') and bot.calls[0][1].endswith('XAUUSD 1M')
                assert bot.calls[1][1] == IMAGE
                with pytest.raises(HTTPException) as error:
                    await retest.retest(request, source_id, 42, uuid4(), False)
                assert error.value.status_code == 422
                m.grouped_id = 99
                with pytest.raises(HTTPException) as error:
                    await retest.retest(request, source_id, 42, uuid4(), True)
                assert error.value.status_code == 502
                assert await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE source_id=$1', source_id) == 1
            finally:
                await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', source_id)
                await pool.execute('DELETE FROM sources WHERE id=$1', source_id)
    asyncio.run(run())


def test_unknown_source_never_reads_telegram(monkeypatch):
    monkeypatch.setattr(retest.ai_analysis, 'enabled_sources', AsyncMock(return_value=[]))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None)))
    with pytest.raises(HTTPException) as error:
        asyncio.run(retest.posts(request, 9))
    assert error.value.status_code == 404
