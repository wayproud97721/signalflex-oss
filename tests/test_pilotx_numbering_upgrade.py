import asyncio
import os
from uuid import uuid4

import asyncpg
import pytest

from scripts.backup_common import local_migrations
from signalflex.migrate import migrate
from signalflex.migration_compat import legacy_migrations, upgrade_numbering


@pytest.mark.skipif(not os.environ.get('TEST_BACKUP_ADMIN_DSN'),reason='Dedicated PostgreSQL required')
def test_legacy_receipts_survive_explicit_atomic_upgrade(monkeypatch, tmp_path):
    from urllib.parse import urlsplit,urlunsplit
    async def scenario():
        admin_url=os.environ['TEST_BACKUP_ADMIN_DSN']
        admin=await asyncpg.connect(admin_url)
        name='signalflex_numbering_'+uuid4().hex+'_test'
        await admin.execute('CREATE DATABASE "'+name+'" TEMPLATE template0')
        parts=urlsplit(admin_url)
        url=urlunsplit((parts.scheme,parts.netloc,'/'+name,parts.query,''))
        conn=await asyncpg.connect(url)
        try:
            local=local_migrations()
            historical=legacy_migrations(local)
            await conn.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY,checksum text NOT NULL,applied_at timestamptz NOT NULL DEFAULT now())')
            for version,item in sorted(historical.items()):
                await conn.execute(item['sql'])
                await conn.execute('INSERT INTO schema_migrations(version,checksum) VALUES($1,$2)',version,item['checksum'])
            await conn.execute('INSERT INTO pilotx_export_activation VALUES(true,now())')
            await conn.execute("INSERT INTO pilotx_export_receipts(message_id,revision,status,attempt_count,retry_after) VALUES(1,1,'retry',3,now()+interval '1 minute')")
            receipts=await conn.fetch('SELECT * FROM pilotx_export_receipts')
            activation=await conn.fetch('SELECT * FROM pilotx_export_activation')
            monkeypatch.setenv('DATABASE_URL',url)
            with pytest.raises(RuntimeError,match='Legacy PilotX numbering'):
                await migrate()
            await conn.execute("UPDATE schema_migrations SET checksum='untrusted' WHERE version='036_pilotx_export.sql'")
            with pytest.raises(ValueError,match='checksum_mismatch'):
                await upgrade_numbering(conn,local,apply=True)
            assert await conn.fetchval("SELECT to_regclass('destination_routes')") is None
            assert await conn.fetch('SELECT * FROM pilotx_export_receipts')==receipts
            await conn.execute("UPDATE schema_migrations SET checksum=$1 WHERE version='036_pilotx_export.sql'",historical['036_pilotx_export.sql']['checksum'])
            # An encrypted archive with the old numbering still restores without replay.
            from scripts import backup
            from scripts.backup_common import check_tables, manifest_tables
            from scripts.restore import restore_backup
            from cryptography.fernet import Fernet
            manifest={'migrations':[{'version':v,'checksum':item['checksum']} for v,item in sorted(historical.items())]}
            old_tables=manifest_tables(manifest)
            monkeypatch.setattr(backup,'TABLES',old_tables)
            async def check_old(database):
                await check_tables(database,old_tables)
            monkeypatch.setattr(backup,'check_tables',check_old)
            monkeypatch.setenv('BACKUP_ENCRYPTION_KEY',Fernet.generate_key().decode())
            archive=tmp_path/'legacy.sfbak'
            await backup.create_backup(url,archive)
            target='signalflex_restore_'+uuid4().hex
            await restore_backup(admin_url,archive,target)
            restored=await asyncpg.connect(admin_url,database=target)
            try:
                assert await restored.fetch('SELECT * FROM pilotx_export_receipts')==receipts
                assert await restored.fetch('SELECT * FROM pilotx_export_activation')==activation
                assert await restored.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'")=='true'
            finally:
                await restored.close()
            plan=await upgrade_numbering(conn,local)
            assert plan['status']=='review_required'
            assert await conn.fetchval("SELECT to_regclass('destination_routes')") is None
            assert await upgrade_numbering(conn,local,apply=True)=={'status':'upgraded','renamed':plan['renamed']}
            assert await conn.fetch('SELECT * FROM pilotx_export_receipts')==receipts
            assert await conn.fetch('SELECT * FROM pilotx_export_activation')==activation
            assert await conn.fetchval("SELECT to_regclass('destination_routes')")=='destination_routes'
            await migrate()
            assert (await upgrade_numbering(conn,local,apply=True))['status']=='no_legacy_numbering'
        finally:
            await conn.close()
            await admin.close()
    asyncio.run(scenario())
