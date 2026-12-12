"""Original-first delivery acceptance against isolated PostgreSQL and a recording bot."""
import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from signalflex import ai_engine, ai_standardized
from signalflex.delivery import PermanentFailure
from signalflex.migrate import migrate

pytestmark = pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
PEER, TOPIC = -100987654321, 17
IMAGE = b'\x89PNG\r\n\x1a\nORIGINAL-BYTES-NOT-UPSCALED'


class RecordingBot:
    def __init__(self, fail_at=None, error=None):
        self.calls, self.fail_at, self.error = [], fail_at, error or TimeoutError()
        self.attempts = 0

    async def verify(self):
        return self

    async def record(self, kind, payload, peer, options):
        self.attempts += 1
        if self.attempts == self.fail_at:
            raise self.error
        assert peer == PEER
        assert options['message_thread_id'] == TOPIC
        self.calls.append((kind, payload, options))
        return SimpleNamespace(id=100 + len(self.calls))

    async def send_message(self, peer, text, **options):
        assert len(text.encode('utf-16-le')) // 2 <= 4096
        return await self.record('text', text, peer, options)

    async def send_file(self, peer, path, **options):
        return await self.record('image', Path(path).read_bytes(), peer, options)


def test_album_member_originals_deliver_in_order_without_ai(monkeypatch):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            ids = [await create(pool, tag, text=caption, image=IMAGE + bytes([i]))
                   for i, caption in enumerate(['First caption', None, 'Third caption'])]
            bot = RecordingBot()
            for _ in ids:
                assert await ai_standardized.original_next(pool, lambda _: bot)
            assert [c[1] for c in bot.calls if c[0] == 'image'] == [IMAGE + bytes([i]) for i in range(3)]
            assert [c[1] for c in bot.calls if c[0] == 'text'] == ['First caption', 'Third caption']
            jobs = await pool.fetch('SELECT * FROM ai_jobs WHERE id=ANY($1::bigint[]) ORDER BY id', ids)
            assert all(j['status'] == 'queued' and j['original_status'] == 'delivered' for j in jobs)
            assert not await ai_standardized.original_next(pool, lambda _: bot)
    asyncio.run(scenario())


@asynccontextmanager
async def database(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
    await migrate()
    pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=4)
    tag = 'standardized-test-' + uuid.uuid4().hex
    monkeypatch.setattr(ai_engine, 'destination', AsyncMock(return_value=({'id': 1, 'token': 'fake'}, PEER, TOPIC)))
    try:
        yield pool, tag
    finally:
        await pool.execute("DELETE FROM alerts WHERE kind='ai_delivery_uncertain' AND details->>'job_id' IN (SELECT id::text FROM ai_jobs WHERE source_label=$1)", tag)
        await pool.execute('DELETE FROM ai_jobs WHERE source_label=$1', tag)
        await pool.close()


async def create(pool, tag, *, text='Original text', image=IMAGE, root=None, revision=1):
    job_id = await pool.fetchval("""INSERT INTO ai_jobs
        (authorized_confirmed,source_label,input_text,image,image_mime,input_sha256,standardized_output,root_job_id,revision)
        VALUES(true,$1,$2,$3,$4,$5,true,$6,$7) RETURNING id""",
        tag, text, image, 'image/png' if image is not None else None, uuid.uuid4().hex, root, revision)
    if root is None:
        await pool.execute('UPDATE ai_jobs SET root_job_id=id WHERE id=$1', job_id)
    return job_id


def test_original_text_then_exact_image_then_analysis_in_same_topic(monkeypatch):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            text = 'Original caption: ' + '🚀' * 2600
            job_id = await create(pool, tag, text=text)
            bot = RecordingBot()
            assert await ai_standardized.original_next(pool, lambda _: bot)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            assert job['original_status'] == 'delivered'
            assert [c[0] for c in bot.calls] == ['text', 'text', 'image']
            assert ''.join(c[1] for c in bot.calls if c[0] == 'text') == text
            assert bot.calls[-1][1] == IMAGE and bot.calls[-1][2]['caption'] == ''
            assert job['original_message_ids'] == [101, 102, 103]
            assert all(c[2]['reply_to'] == 101 for c in bot.calls[1:])
            await pool.execute("UPDATE ai_jobs SET output_text='Standardized AI analysis',status='approved' WHERE id=$1", job_id)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            assert await ai_standardized.send_analysis(job, bot, PEER, TOPIC, pool=pool) == [104]
            assert bot.calls[3][0:2] == ('text', 'Standardized AI analysis')
            assert bot.calls[3][2]['reply_to'] == 103
            assert bot.calls[3][2]['allow_missing_reply'] is True
            assert sum(c[0] == 'image' for c in bot.calls) == 1
            assert not await ai_standardized.original_next(pool, lambda _: bot)
    asyncio.run(scenario())


@pytest.mark.parametrize('fail_at,error', [(1, TimeoutError()), (2, TimeoutError()), (2, ValueError('send failed')), (2, PermanentFailure('rejected'))])
def test_unconfirmed_original_is_quarantined_and_never_automatically_replayed(monkeypatch, fail_at, error):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            job_id = await create(pool, tag)
            bot = RecordingBot(fail_at, error)
            assert await ai_standardized.original_next(pool, lambda _: bot)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            assert job['original_status'] == 'uncertain' and job['status'] == 'uncertain'
            assert job['original_message_ids'] == ([] if fail_at == 1 else [101])
            attempts = bot.attempts
            assert not await ai_standardized.original_next(pool, lambda _: bot)
            assert bot.attempts == attempts
    asyncio.run(scenario())


def test_changed_topic_refuses_analysis_and_revision_original(monkeypatch):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            root = await create(pool, tag)
            bot = RecordingBot()
            assert await ai_standardized.original_next(pool, lambda _: bot)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', root)
            attempts = bot.attempts
            with pytest.raises(PermanentFailure, match='destination and topic'):
                await ai_standardized.send_analysis(job, bot, PEER, TOPIC + 1, pool=pool)
            assert bot.attempts == attempts
            await pool.execute("UPDATE ai_jobs SET status='delivered' WHERE id=$1", root)
            revision = await create(pool, tag, root=root, revision=2)
            monkeypatch.setattr(ai_engine, 'destination', AsyncMock(return_value=({'id': 1, 'token': 'fake'}, PEER, TOPIC + 1)))
            assert await ai_standardized.original_next(pool, lambda _: bot)
            revised = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', revision)
            assert revised['original_status'] == 'failed'
            assert bot.attempts == attempts
    asyncio.run(scenario())


def test_edited_original_and_analysis_reply_to_first_signal_not_new_revision(monkeypatch):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            root = await create(pool, tag, text='Original BUY 3500')
            bot = RecordingBot()
            assert await ai_standardized.original_next(pool, lambda _: bot)
            await pool.execute("UPDATE ai_jobs SET status='delivered' WHERE id=$1", root)
            revision = await create(pool, tag, text='Corrected BUY 3501', image=None, root=root, revision=2)
            assert await ai_standardized.original_next(pool, lambda _: bot)
            assert bot.calls[-1][1] == 'Edited\nCorrected BUY 3501'
            assert bot.calls[-1][2]['reply_to'] == 101
            await pool.execute("UPDATE ai_jobs SET output_text='Revised analysis',status='approved' WHERE id=$1", revision)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', revision)
            await ai_standardized.send_analysis(job, bot, PEER, TOPIC, pool=pool)
            assert bot.calls[-1][1] == 'Edited\nRevised analysis'
            assert bot.calls[-1][2]['allow_missing_reply'] is False
            assert bot.calls[-1][2]['reply_to'] == 102
    asyncio.run(scenario())


def test_partial_analysis_reports_confirmed_ids_for_uncertain_reconciliation(monkeypatch):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            job_id = await create(pool, tag, image=None)
            original_bot = RecordingBot()
            assert await ai_standardized.original_next(pool, lambda _: original_bot)
            await pool.execute("UPDATE ai_jobs SET output_text=$2,status='approved' WHERE id=$1", job_id, 'analysis ' * 700)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            bot = RecordingBot(fail_at=2)
            with pytest.raises(ai_engine.PartialSend) as caught:
                await ai_standardized.send_analysis(job, bot, PEER, TOPIC, pool=pool)
            assert caught.value.partial_ids == [101]
            assert bot.calls[0][2]['reply_to'] == 101
    asyncio.run(scenario())


@pytest.mark.parametrize('caption', [None, 'UPDATE XAUUSD 1M'])
@pytest.mark.parametrize('expired', [False, True])
def test_analysis_replies_to_original_image_without_repeating_image_or_caption(monkeypatch, caption, expired):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            job_id = await create(pool, tag, text=caption)
            bot = RecordingBot()
            await ai_standardized.original_next(pool, lambda _: bot)
            await pool.execute("UPDATE ai_jobs SET output_text='Clear reviewed analysis',status='approved' WHERE id=$1", job_id)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            if expired:
                await pool.execute('UPDATE ai_jobs SET image=NULL,image_mime=NULL WHERE id=$1', job_id)
                job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            count = len(bot.calls)
            receipts = await ai_standardized.send_analysis(job, bot, PEER, TOPIC, pool=pool)
            assert len(receipts) == 1 and len(bot.calls) == count + 1
            kind, text, options = bot.calls[-1]
            assert kind == 'text' and text == 'Clear reviewed analysis'
            assert options['reply_to'] == job['original_message_ids'][-1]
            assert sum(c[0] == 'image' for c in bot.calls) == 1
    asyncio.run(scenario())


def test_analysis_overflow_failure_preserves_text_receipt(monkeypatch):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            job_id = await create(pool, tag)
            await ai_standardized.original_next(pool, lambda _: RecordingBot())
            await pool.execute("UPDATE ai_jobs SET output_text=$2,status='approved' WHERE id=$1", job_id, 'details ' * 700)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            bot = RecordingBot(fail_at=2)
            with pytest.raises(ai_engine.PartialSend) as error:
                await ai_standardized.send_analysis(job, bot, PEER, TOPIC, pool=pool)
            assert error.value.partial_ids == [101]
            assert bot.calls[0][0] == 'text'
    asyncio.run(scenario())


def test_definite_original_rejection_is_failed_not_unknown(monkeypatch, caplog):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            job_id = await create(pool, tag)
            bot = RecordingBot(1, PermanentFailure('private provider payload'))
            assert await ai_standardized.original_next(pool, lambda _: bot)
            job = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            assert job['original_status'] == job['status'] == 'failed'
            assert job['original_message_ids'] == []
            assert not await ai_standardized.original_next(pool, lambda _: bot)
            assert 'private provider payload' not in caplog.text
            assert 'PermanentFailure' in caplog.text
    asyncio.run(scenario())


@pytest.mark.parametrize('source', ['UPDATE XAUUSD', 'XAUUSD BUY 1230 SL 1220 TP 1234'])
def test_unclear_standardized_reading_keeps_only_supported_levels(monkeypatch, source):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            job_id = await create(pool, tag, text=source, image=None)
            await pool.execute("UPDATE ai_jobs SET status='processing',original_status='delivered' WHERE id=$1", job_id)
            job = dict(await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id))
            monkeypatch.setattr(ai_engine, 'call', AsyncMock(return_value={
                'kind': 'update' if source.startswith('UPDATE') else 'signal',
                'symbol': 'XAUUSD', 'stop_loss': '999',
                'take_profits': ['1234'], 'uncertain_fields': ['stop_loss']}))
            config = {**ai_engine.DEFAULTS, 'auto_send_verified': False}
            assert await ai_engine.process_standardized(pool, job, config, object()) == 'approved'
            saved = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', job_id)
            assert saved['status'] == 'approved'
            # The random source fixture ID may itself contain these digits.
            # Check the signal body, not its unrelated source attribution.
            body = saved['output_text'].split('📡 ')[0]
            assert '999' not in body and body.count('Check:') == 1
            if source.startswith('UPDATE'):
                assert 'TRADE UPDATE' in body and '1234' not in body
            else:
                assert 'Entry: 1230' in body and 'Take Profit: 1234' in body
                assert 'Stop Loss:' not in body
    asyncio.run(scenario())


def test_ai_reads_while_original_sends_but_analysis_still_follows_original(monkeypatch):
    async def scenario():
        async with database(monkeypatch) as (pool, tag):
            job_id = await create(pool, tag, text='Original signal')
            # The AI call starts at once; it no longer waits for the original send.
            claimed = await ai_engine.claim(pool, 'queued', 'processing')
            assert claimed and claimed['id'] == job_id and claimed['original_status'] == 'pending'
            await pool.execute("UPDATE ai_jobs SET output_text='Standardized AI analysis',status='approved' WHERE id=$1", job_id)
            # A finished analysis never goes out before its original.
            assert await ai_engine.claim(pool, 'approved', 'sending') is None
            bot = RecordingBot()
            assert await ai_standardized.original_next(pool, lambda _: bot)
            assert (await pool.fetchrow('SELECT original_status FROM ai_jobs WHERE id=$1', job_id))['original_status'] == 'delivered'
            assert [c[0] for c in bot.calls] == ['text', 'image']
            assert (await ai_engine.claim(pool, 'approved', 'sending'))['id'] == job_id
            # A failed original keeps the AI from starting.
            failed = await create(pool, tag, text='Second signal')
            await pool.execute("UPDATE ai_jobs SET original_status='failed' WHERE id=$1", failed)
            assert await ai_engine.claim(pool, 'queued', 'processing') is None
    asyncio.run(scenario())
