"""Leftover temp files are swept and every cleanup run is recorded."""
import asyncio, json, os, time
import asyncpg
import pytest
from signalflex import retention
from signalflex.migrate import migrate


def test_temp_sweep_removes_only_old_signalflex_leftovers(tmp_path):
    old = tmp_path / 'signalflex-abc'; old.mkdir(); (old / 'photo.jpg').write_bytes(b'x' * 100)
    fresh = tmp_path / 'signalflex-new'; fresh.mkdir()
    other = tmp_path / 'keepme'; other.mkdir()
    past = time.time() - 7 * 3600
    for path in (old, other):
        os.utime(path, (past, past))
    assert retention.temp_files(root=tmp_path) == {'count': 1, 'bytes': 100}
    assert old.exists()
    assert retention.temp_files(root=tmp_path, delete=True)['count'] == 1
    assert not old.exists() and fresh.exists() and other.exists()


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_cleanup_all_records_status(monkeypatch, tmp_path):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        monkeypatch.setattr(retention.tempfile, 'gettempdir', lambda: str(tmp_path))
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=2)
        try:
            status = await retention.cleanup_all(pool, manual=True)
            assert status['ok'] and status['manual'] and 'temp_files' in status['removed']
            saved = json.loads(await pool.fetchval("SELECT value FROM app_settings WHERE key='cleanup_status'"))
            assert saved['ok'] and saved['removed'] == status['removed']
        finally:
            await pool.close()
    asyncio.run(scenario())
