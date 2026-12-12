import asyncio
from unittest.mock import AsyncMock

from signalflex import ai_engine


def test_enqueue_hint_during_empty_claim_is_not_lost(monkeypatch):
    async def scenario():
        wake = asyncio.Event()
        checked_again = asyncio.Event()
        calls = 0

        async def step(pool, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                # A source transaction commits after the empty queue read.
                wake.set()
            else:
                checked_again.set()
            return False

        monkeypatch.setattr(ai_engine, 'step', step)
        monkeypatch.setattr(ai_engine, 'prune', AsyncMock())
        monkeypatch.setattr(ai_engine.ai_connections, 'prune', AsyncMock())
        worker = asyncio.create_task(ai_engine._run_owned_ai_processing(
            object(), wake, idle_seconds=60))
        try:
            await asyncio.wait_for(checked_again.wait(), 1)
            assert calls == 2
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(scenario())
