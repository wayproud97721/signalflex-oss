"""Workers and supervisor share the singleton lock connection concurrently."""
import asyncio
import os
import asyncpg
import pytest
from signalflex.runtime import Runtime

pytestmark=pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated migrated PostgreSQL required')


def test_concurrent_ownership_checks_share_one_lock_connection(monkeypatch):
    async def scenario():
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'],min_size=1,max_size=4)
        runtime=Runtime(pool)
        runtime.lock=await pool.acquire()
        try:
            runtime.delivery_enabled=True
            runtime.clients={'collector':object()}
            async def no_bot(pool):return None
            monkeypatch.setattr('signalflex.runtime.delivery_bot_configuration',no_bot)
            # Delivery worker, edit worker and supervisor all verify ownership at once.
            results=await asyncio.gather(*[runtime.can_claim() for _ in range(20)],
                *[runtime.verify_ownership() for _ in range(20)])
            assert results[:20]==[False]*20
        finally:
            await pool.release(runtime.lock)
            await pool.close()
    asyncio.run(scenario())
