import asyncio
import os
from pathlib import Path
import uuid
import asyncpg
from cryptography.fernet import Fernet, InvalidToken
import pytest
from scripts.backup import create_backup
from scripts.restore import restore_backup
from scripts.backup_common import read_archive, TABLES
from signalflex.migrate import migrate


def test_restore_rejects_production_names_before_connecting():
    async def scenario():
        for name in ('signalflex','postgres','other_project','signalflex_restore_x; DROP DATABASE postgres'):
            with pytest.raises(ValueError):
                await restore_backup('unused','unused',name)
    asyncio.run(scenario())


@pytest.mark.skipif(not os.environ.get('TEST_BACKUP_ADMIN_DSN'),reason='Isolated backup-test PostgreSQL required')
@pytest.mark.parametrize("legacy", [False, True])
def test_encrypted_database_roundtrip_and_non_destructive_restore(monkeypatch,tmp_path,legacy):
    async def scenario():
        admin_dsn=os.environ['TEST_BACKUP_ADMIN_DSN']
        source='signalflex_backup_test_'+uuid.uuid4().hex[:12]
        target='signalflex_restore_'+uuid.uuid4().hex
        admin=await asyncpg.connect(admin_dsn)
        await admin.execute('CREATE DATABASE "'+source+'" TEMPLATE template0 ENCODING \'UTF8\'')
        await admin.close()
        # Same server, independent source DB; no production DATABASE_URL ever used.
        from urllib.parse import urlsplit,urlunsplit
        parts=urlsplit(admin_dsn)
        source_dsn=urlunsplit((parts.scheme,parts.netloc,'/'+source,parts.query,''))
        monkeypatch.setenv('DATABASE_URL',source_dsn)
        monkeypatch.setenv('BACKUP_ENCRYPTION_KEY',Fernet.generate_key().decode())
        tables = TABLES
        if legacy:
            from scripts import backup, backup_common
            migration_dir=tmp_path/'legacy_migrations';migration_dir.mkdir()
            for path in sorted(Path('migrations').glob('*.sql'))[:12]:
                (migration_dir/path.name).write_bytes(path.read_bytes())
            monkeypatch.setenv('MIGRATIONS_DIR',str(migration_dir))
            tables=tuple(t for t in TABLES if backup_common.TABLE_INTRODUCED[t]<=12)
            monkeypatch.setattr(backup,'TABLES',tables)
            async def legacy_check(conn):await backup_common.check_tables(conn,tables)
            monkeypatch.setattr(backup,'check_tables',legacy_check)
        await migrate()
        conn=await asyncpg.connect(source_dsn)
        try:
            await conn.execute("INSERT INTO team_users(email,role) VALUES('backup@gmail.com','owner'),('manager@example.test','manager')")
            await conn.execute("INSERT INTO accounts(label,session_secret_ref) VALUES('first','SESSION_A'),('second','SESSION_B')")
            await conn.execute("INSERT INTO sources(telegram_peer_id,title) VALUES(-1001,'à¦¬à¦¾à¦‚à¦²à¦¾ ðŸ˜€ chart')")
            await conn.execute('UPDATE accounts SET owner_user_id=1')
            await conn.execute('INSERT INTO account_assignments(user_id,account_id) VALUES(2,1)')
            await conn.execute("INSERT INTO team_invites(email,role,token_hash,expires_at,created_by) VALUES('invited@example.test','member','hashed-test-token',now()+interval '1 day',1)")
            await conn.execute('INSERT INTO account_sources SELECT id,1 FROM accounts')
            await conn.execute("INSERT INTO checkpoints(account_id,source_id,last_message_id) VALUES(1,1,7)")
            await conn.execute("INSERT INTO messages(source_id,telegram_message_id,posted_at,text,entities_json) VALUES(1,7,now(),$1,'[{\"_\":\"MessageEntityBold\",\"offset\":3,\"length\":4}]')",'ðŸ˜€ bold\n\tline\\slash')
            await conn.execute("INSERT INTO deliveries(message_id,destination_peer_id,status) VALUES(1,-2001,'uncertain')")
            await conn.execute("INSERT INTO alerts(kind,details) VALUES('delivery_uncertain','{\"delivery_id\":1}')")
            await conn.execute("INSERT INTO alert_notifications(alert_id,channel) VALUES(1,'email')")
            await conn.execute("INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id) VALUES(1,'already-encrypted-session',123)")
            await conn.execute("INSERT INTO app_settings(key,value) VALUES('enabled','true'),('destination','-2001')")
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','test setup')")
            if not legacy:
                route_id = await conn.fetchval("INSERT INTO destination_routes(label,peer_id,source_ids,verified_bot_id,discovery_account_id) VALUES('Secondary',-2002,ARRAY[1]::bigint[],42,1) RETURNING id")
                await conn.execute('UPDATE deliveries SET routing_id=$1 WHERE id=1', route_id)
                await conn.execute("INSERT INTO direct_media_policies(source_id,route_id,allowed) VALUES (1,NULL,'{}'),(1,$1,ARRAY['text','poll'])", route_id)
                from signalflex.secrets import encrypt
                monkeypatch.setenv('SESSION_ENCRYPTION_KEY', Fernet.generate_key().decode())
                await conn.execute('INSERT INTO ai_examples(created_by,source_id,input_text,approved_output) VALUES(1,1,$1,$2)',
                                   encrypt('BUY P1'), encrypt('ENTRY P1'))
                await conn.execute("""INSERT INTO ai_calls(connection_name,provider,model,ok,example_ids)
                    VALUES('Synthetic','custom','test',true,ARRAY[1]::bigint[])""")
            # Sequence values can exceed existing IDs after rollback/deletion.
            await conn.fetchval("SELECT nextval(pg_get_serial_sequence('accounts','id'))")
            original={table:[dict(r) for r in await conn.fetch('SELECT * FROM '+table)] for table in tables}
        finally:
            await conn.close()
        file=tmp_path/'roundtrip.sfbak'
        manifest=await create_backup(source_dsn,file)
        assert 'à¦¬à¦¾à¦‚à¦²à¦¾'.encode() not in file.read_bytes()
        assert b'already-encrypted-session' not in file.read_bytes()
        assert manifest['tables']['account_sessions']['rows']==1
        with pytest.raises(FileExistsError):
            await create_backup(source_dsn,file)
        if legacy:monkeypatch.delenv('MIGRATIONS_DIR')
        result=await restore_backup(admin_dsn,file,target)
        assert result['forwarding_enabled'] is False
        restored=await asyncpg.connect(admin_dsn,database=target)
        try:
            for table in tables:
                if table not in ('app_settings','audit_events'):
                    rows=[dict(r) for r in await restored.fetch('SELECT * FROM '+table)]
                    assert rows==original[table],table
            assert await restored.fetchval("SELECT value FROM app_settings WHERE key='enabled'")=='false'
            assert await restored.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'")=='true'
            from signalflex.settings import operational_settings
            monkeypatch.setenv('ALERT_BOT_TOKEN','test-only-token')
            monkeypatch.setenv('ALERT_CHAT_ID','-123')
            monkeypatch.setenv('HEARTBEAT_URL','https://example.test/never-contact')
            restored_config=await operational_settings(restored)
            assert not any(restored_config[name]['enabled'] for name in ('telegram','email','heartbeat'))
            assert await restored.fetchval("SELECT value FROM app_settings WHERE key='destination'")=='-2001'
            assert await restored.fetchval('SELECT count(*) FROM schema_migrations')==len(manifest['migrations'])
            if legacy:
                assert len(manifest['migrations'])==12
                assert await restored.fetchval("SELECT to_regclass('public.edit_jobs')") is None
                assert await restored.fetchval("SELECT to_regclass('public.recovery_runs')") is None
            assert await restored.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES('third','SESSION_C') RETURNING id")==4
            assert await restored.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-1002,'Other') RETURNING id")==2
            assert await restored.fetchval("INSERT INTO messages(source_id,telegram_message_id,posted_at) VALUES(1,8,now()) RETURNING id")==2
            assert await restored.fetchval("INSERT INTO deliveries(message_id,destination_peer_id) VALUES(2,-2001) RETURNING id")==2
            assert await restored.fetchval("INSERT INTO alerts(kind) VALUES('new') RETURNING id")==2
            assert await restored.fetchval("INSERT INTO audit_events(actor,action) VALUES('owner','check') RETURNING id")==3
            before=await restored.fetchval('SELECT count(*) FROM accounts')
            with pytest.raises(ValueError):
                await restore_backup(admin_dsn,file,target)
            assert await restored.fetchval('SELECT count(*) FROM accounts')==before
        finally:
            await restored.close()
        # Restoring a copy cannot change live source activation state.
        source_conn=await asyncpg.connect(source_dsn)
        try:
            assert await source_conn.fetchval("SELECT value FROM app_settings WHERE key='enabled'")=='true'
        finally:
            await source_conn.close()
        wrong=Fernet.generate_key().decode()
        monkeypatch.setenv('BACKUP_ENCRYPTION_KEY',wrong)
        with pytest.raises(InvalidToken):
            read_archive(file)
    asyncio.run(scenario())


@pytest.mark.parametrize('tamper', ['missing', 'unexpected', 'traversal'])
def test_archive_schema_members_rejected(monkeypatch,tmp_path,tamper):
    import io,json,zipfile,hashlib
    from scripts.backup_common import local_migrations,manifest_tables,FORMAT
    key=Fernet.generate_key();monkeypatch.setenv('BACKUP_ENCRYPTION_KEY',key.decode())
    manifest={'format':FORMAT,'migrations':[{'version':name,'checksum':data['checksum']} for name,data in list(local_migrations().items())[:12]],'tables':{}}
    tables=manifest_tables(manifest)
    packed=io.BytesIO()
    with zipfile.ZipFile(packed,'w') as z:
        for table in tables:
            manifest['tables'][table]={'sha256':hashlib.sha256(b'').hexdigest()}
            if tamper!='missing' or table!=tables[0]:z.writestr(table+'.copy',b'')
        if tamper=='unexpected':z.writestr('edit_jobs.copy',b'')
        if tamper=='traversal':z.writestr('../accounts.copy',b'')
        z.writestr('manifest.json',json.dumps(manifest))
    file=tmp_path/'tampered.sfbak';file.write_bytes(Fernet(key).encrypt(packed.getvalue()))
    with pytest.raises(ValueError):read_archive(file)
