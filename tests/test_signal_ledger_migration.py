"""Storage contract for the facts ledger, independent of the raw queue."""
import asyncio
import os

import asyncpg
import pytest

from signalflex.migrate import migrate


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_signal_ledger_is_independent_and_unique(monkeypatch):
    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            cols = await conn.fetch("SELECT column_name FROM information_schema.columns WHERE table_name='signal_ledger'")
            assert not {'text', 'image', 'input_text', 'media_reference', 'extraction'} & {r[0] for r in cols}
            insert = """INSERT INTO signal_ledger(origin, receipt_id, source_id, source_title,
                source_message_ids, destination_peer_id, delivered_at, kind, status)
                VALUES ('direct', -42, -1, 'Sample', ARRAY[10], -9, now(), 'signal', 'open')
                ON CONFLICT DO NOTHING RETURNING id"""
            assert await conn.fetchval(insert)
            assert await conn.fetchval(insert) is None
            claim = """INSERT INTO daily_summary_runs(report_date, destination_peer_id, status, part_count)
                VALUES ('2000-01-01', -9, 'sending', 1) ON CONFLICT DO NOTHING RETURNING report_date"""
            assert await conn.fetchval(claim)
            assert await conn.fetchval(claim) is None
        finally:
            await tx.rollback()
            await conn.close()

    asyncio.run(run())
