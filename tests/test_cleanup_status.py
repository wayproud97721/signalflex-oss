"""Leftover temp files are swept and every cleanup run is recorded."""
import asyncio, json, os, time
import asyncpg
import pytest
from signalflex import retention
from signalflex.migrate import migrate


def test_temp_sweep_removes_only_old_signalflex_leftovers(tmp_path):
    old = tmp_path / 'signalflex-abcdefgh'; old.mkdir(); (old / 'photo.jpg').write_bytes(b'x' * 100)
    fresh = tmp_path / 'signalflex-12345678'; fresh.mkdir()
    other = tmp_path / 'keepme'; other.mkdir()
    past = time.time() - 13 * 3600
    backup = tmp_path / 'signalflex-archive1'
    backup.mkdir()
    (backup / 'backup.dump').write_bytes(b'sample')
    archive = tmp_path / 'signalflex-snapshot'
    archive.write_bytes(b'fixture')
    for path in (old / 'photo.jpg', old, other, backup / 'backup.dump', backup, archive):
        os.utime(path, (past, past))
    assert retention.temp_files(root=tmp_path) == {'count': 1, 'bytes': 100}
    assert old.exists()
    assert retention.temp_files(root=tmp_path, delete=True)['count'] == 1
    assert not old.exists() and fresh.exists() and other.exists()
    assert archive.is_file() and (backup / "backup.dump").is_file()


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_cleanup_all_records_status(monkeypatch, tmp_path):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        monkeypatch.setattr(retention.tempfile, 'gettempdir', lambda: str(tmp_path))
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=2)
        try:
            status = await retention.cleanup_all(pool, manual=True)
            assert status['ok'] and status['manual'] and status['dry_run'] and not status['removed']
            assert 'temp_files' in status['counts']
            saved = json.loads(await pool.fetchval("SELECT value FROM app_settings WHERE key='cleanup_status'"))
            assert saved['ok'] and saved['removed'] == status['removed']
        finally:
            await pool.close()
    asyncio.run(scenario())


def test_restored_cleanup_flags_cannot_activate_removal():
    from unittest.mock import AsyncMock
    pool = AsyncMock()
    pool.fetchval.return_value = '{"server_dry_run":false,"group_dry_run":false}'
    rules = asyncio.run(retention.policy(pool))
    assert rules.server_dry_run and rules.group_dry_run


def test_owner_activation_requires_independent_confirmations():
    from signalflex.history import CleanupChoice, update_cleanup_policy
    from types import SimpleNamespace
    from fastapi import HTTPException
    for options in [
        dict(server_dry_run=False, confirm_main=True),
        dict(group_dry_run=False, confirm_server=True),
        dict(group_dry_run=False, confirm_main=True, group_enabled=False),
        dict(group_dry_run=False, server_dry_run=False, confirm_main=True),
    ]:
        with pytest.raises(HTTPException) as blocked:
            CleanupChoice(**options).confirmed_policy()
        assert blocked.value.status_code == 409
    with pytest.raises(HTTPException) as denied:
        asyncio.run(update_cleanup_policy(CleanupChoice(), SimpleNamespace(
            state=SimpleNamespace(principal={'role':'manager'}))))
    assert denied.value.status_code == 403
    policy = CleanupChoice(group_enabled=False).confirmed_policy()
    assert policy.group_dry_run and policy.server_dry_run
    assert CleanupChoice(group_enabled=True).confirmed_policy().group_dry_run


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_owner_policy_and_forced_preview_inside_rollback(monkeypatch):
    from contextlib import asynccontextmanager
    from fastapi import HTTPException
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from signalflex.history import CleanupChoice, update_cleanup_policy
    from signalflex import ai_engine

    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction(isolation='repeatable_read')
        await tx.start()

        @asynccontextmanager
        async def acquire():
            yield conn

        request = SimpleNamespace(state=SimpleNamespace(principal={'role':'owner'}),
            app=SimpleNamespace(state=SimpleNamespace(pool=SimpleNamespace(acquire=acquire))))
        try:
            await conn.execute("DELETE FROM app_settings WHERE key='external_effects_suspended'")
            monkeypatch.setattr(ai_engine, 'destination', AsyncMock(return_value=({'id':7},-600065,13)))
            choice = CleanupChoice(group_dry_run=False, server_dry_run=False,
                confirm_main=True, confirm_server=True)
            saved = await update_cleanup_policy(choice, request)
            assert not saved['group_dry_run'] and not saved['server_dry_run']
            assert 'confirm_main' not in saved
            assert not (await retention.policy(conn)).server_dry_run
            binding = await conn.fetchval("SELECT value FROM app_settings WHERE key='group_cleanup_binding'")
            assert json.loads(binding) == [7,-600065,13]
            # No cleanup performed. Verify the mode handed to the counting step.
            sweep = AsyncMock(return_value={})
            monkeypatch.setattr(retention, '_sweep', sweep)
            rules, _ = await retention.prune(request.app.state.pool, force_preview=True)
            assert rules.server_dry_run and sweep.await_args.args[1].server_dry_run
            await update_cleanup_policy(CleanupChoice(group_enabled=False), request)
            assert (await retention.policy(conn)).group_dry_run
            assert json.loads(await conn.fetchval("SELECT value FROM app_settings WHERE key='group_cleanup_binding'")) is None
            await update_cleanup_policy(CleanupChoice(group_enabled=True), request)
            assert (await retention.policy(conn)).group_dry_run
            await conn.execute("INSERT INTO app_settings(key,value) VALUES('external_effects_suspended','true')")
            with pytest.raises(HTTPException):
                await update_cleanup_policy(choice, request)
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(run())
