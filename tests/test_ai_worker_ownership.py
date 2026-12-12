"""AI rolling deployment ownership using real isolated PostgreSQL sessions."""
import asyncio
import os
import secrets
from unittest.mock import AsyncMock

import asyncpg
import pytest
from signalflex import ai_engine
from signalflex.runtime_ownership import RuntimeNotOwner

pytestmark = pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')


@pytest.fixture(autouse=True)
def isolate_worker_lock(monkeypatch):
    # Keep both workers in each test on one key outside the app lock range.
    monkeypatch.setattr(ai_engine, 'AI_WORKER_LOCK', 1_000_000_000 + secrets.randbelow(1_000_000_000))


async def wait_until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(.01)


def test_standby_never_recovers_active_work_and_takes_over_after_release(monkeypatch):
    async def scenario():
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=6)
        recover = AsyncMock()
        monkeypatch.setattr(ai_engine, 'recover', recover)
        monkeypatch.setattr(ai_engine.ai_connections, 'import_legacy_key', AsyncMock())
        started, cancelled = [], []

        async def work(_pool, **kwargs):
            started.append(asyncio.current_task())
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(asyncio.current_task())

        monkeypatch.setattr(ai_engine, 'step', work)
        first = asyncio.create_task(ai_engine.run_ai_worker(pool, asyncio.Event(), idle_seconds=.03))
        second = None
        try:
            await wait_until(lambda: len(started) == 1)
            second = asyncio.create_task(ai_engine.run_ai_worker(pool, asyncio.Event(), idle_seconds=.03))
            await asyncio.sleep(.15)
            assert recover.await_count == 1 and len(started) == 1
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            await wait_until(lambda: len(started) == 2)
            assert cancelled == started[:1]
            assert recover.await_count == 2
        finally:
            for task in (first, second):
                if task:
                    task.cancel()
            await asyncio.gather(*(t for t in (first, second) if t), return_exceptions=True)
            await pool.close()
    asyncio.run(scenario())


def test_lost_lock_connection_cancels_inflight_work_before_recovering(monkeypatch):
    async def scenario():
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=6)
        cancelled = asyncio.Event()
        starts = []

        async def recovery(_pool):
            if starts:
                assert cancelled.is_set(), 'Previous owner must be stopped before recovery'

        async def work(_pool, **kwargs):
            starts.append(asyncio.current_task())
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        monkeypatch.setattr(ai_engine, 'recover', recovery)
        monkeypatch.setattr(ai_engine.ai_connections, 'import_legacy_key', AsyncMock())
        monkeypatch.setattr(ai_engine, 'step', work)
        worker = asyncio.create_task(ai_engine.run_ai_worker(pool, asyncio.Event(), idle_seconds=.03))
        try:
            await wait_until(lambda: len(starts) == 1)
            # Terminate only the session holding this test's AI-specific lock.
            pid = await pool.fetchval("""SELECT pid FROM pg_locks WHERE locktype='advisory'
                AND classid=0 AND objid=$1 AND objsubid=1 AND granted
                AND database=(SELECT oid FROM pg_database WHERE datname=current_database())""", ai_engine.AI_WORKER_LOCK)
            assert pid
            assert await pool.fetchval('SELECT pg_terminate_backend($1)', pid)
            await asyncio.wait_for(cancelled.wait(), 3)
            await wait_until(lambda: len(starts) == 2)
            assert starts[0].cancelled()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await pool.close()
    asyncio.run(scenario())


def test_failed_recovery_never_starts_processing(monkeypatch):
    async def scenario():
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=4)
        recover = AsyncMock(side_effect=RuntimeError('Recovery unavailable'))
        step = AsyncMock()
        monkeypatch.setattr(ai_engine, 'recover', recover)
        monkeypatch.setattr(ai_engine, 'step', step)
        worker = asyncio.create_task(ai_engine.run_ai_worker(pool, asyncio.Event(), idle_seconds=.03))
        try:
            await wait_until(lambda: recover.await_count >= 2)
            step.assert_not_awaited()
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await pool.close()
    asyncio.run(scenario())


def test_runtime_standby_cannot_recover_and_runtime_loss_stops_ai(monkeypatch, caplog):
    async def scenario():
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=4)
        active = False
        recover = AsyncMock()
        entered, cancelled = asyncio.Event(), asyncio.Event()

        async def ownership():
            if not active:
                raise RuntimeNotOwner('Runtime standby')

        async def work(_pool, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        monkeypatch.setattr(ai_engine, 'recover', recover)
        monkeypatch.setattr(ai_engine.ai_connections, 'import_legacy_key', AsyncMock())
        monkeypatch.setattr(ai_engine, 'step', work)
        worker = asyncio.create_task(ai_engine.run_ai_worker(pool, asyncio.Event(),
            idle_seconds=.03, ownership_check=ownership))
        try:
            await asyncio.sleep(.1)
            recover.assert_not_awaited()
            assert 'AI engine ownership failed' not in caplog.text
            active = True
            await asyncio.wait_for(entered.wait(), 3)
            assert recover.await_count == 1
            active = False
            await asyncio.wait_for(cancelled.wait(), 3)
            await asyncio.sleep(.1)
            assert recover.await_count == 1
            assert 'AI worker lost runtime ownership' in caplog.text
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await pool.close()
    asyncio.run(scenario())
