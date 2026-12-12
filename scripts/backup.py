"""Create an encrypted snapshot: python -m scripts.backup /secure/path/file.sfbak."""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import zipfile
import asyncpg
from scripts.backup_common import TABLES, FORMAT, MAX_BYTES, backup_cipher, columns, check_tables, verified_migrations


async def create_backup(dsn, output):
    output = Path(output)
    if output.exists():
        raise FileExistsError('Backups are never overwritten')
    cipher = backup_cipher()  # Validate key before touching the database.
    conn = await asyncpg.connect(dsn)
    packed = io.BytesIO()
    total = 0
    try:
        # Acquire before starting the MVCC snapshot so a waiting migration cannot
        # commit between the snapshot timestamp and schema-lock acquisition.
        await conn.execute('SELECT pg_advisory_lock_shared(78241021)')
        async with conn.transaction(isolation='repeatable_read',readonly=True):
            await conn.execute("SET LOCAL DateStyle='ISO'; SET LOCAL IntervalStyle='postgres'; SET LOCAL TimeZone='UTC'; SET LOCAL bytea_output='hex'")
            await check_tables(conn)
            migrations = [dict(r) for r in await conn.fetch('SELECT version,checksum FROM schema_migrations ORDER BY version')]
            manifest = {'format':FORMAT,'created_at':datetime.now(timezone.utc).isoformat(),
                'postgres_major':int(await conn.fetchval('SHOW server_version_num')) // 10000,
                'migrations':migrations,'tables':{},'identities':{}}
            verified_migrations(manifest)
            with zipfile.ZipFile(packed,'w',compression=zipfile.ZIP_DEFLATED) as archive:
                for table in TABLES:
                    buffer = io.BytesIO()
                    async def collect(data):
                        nonlocal total
                        total += len(data)
                        if total > MAX_BYTES - 1024 * 1024:
                            raise ValueError('Snapshot exceeds the 256 MiB safety limit')
                        buffer.write(data)
                    cols = await columns(conn,table)
                    result = await conn.copy_from_table(table,schema_name='public',columns=cols,output=collect,format='text',encoding='UTF8')
                    data = buffer.getvalue()
                    manifest['tables'][table] = {'columns':cols,'rows':int(result.split()[-1]),'sha256':hashlib.sha256(data).hexdigest()}
                    archive.writestr(table+'.copy',data)
                identities = await conn.fetch("SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='public' AND is_identity='YES'")
                for row in identities:
                    table,column = row['table_name'],row['column_name']
                    sequence = await conn.fetchval('SELECT pg_get_serial_sequence($1,$2)','public.'+table,column)
                    high_water = await conn.fetchval('SELECT pg_sequence_last_value($1::regclass)',sequence)
                    manifest['identities'][table] = {'column':column,'high_water':high_water}
                archive.writestr('manifest.json',json.dumps(manifest,separators=(',',':')))
    finally:
        await conn.close()
    encrypted = cipher.encrypt(packed.getvalue())
    # Exclusive create means a second job cannot overwrite an existing snapshot.
    fd = os.open(output,os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as stream:
        stream.write(encrypted)
        stream.flush()
        os.fsync(stream.fileno())
    return manifest


async def report_backup_result(dsn, error_type=None):
    """Best effort CLI incident report, never a replacement for an external monitor."""
    conn = None
    try:
        async with asyncio.timeout(3):
            conn = await asyncpg.connect(dsn,timeout=2,command_timeout=1)
            async with conn.transaction():
                # Serialize CLI reporters without waiting indefinitely for another backup.
                if not await conn.fetchval('SELECT pg_try_advisory_xact_lock(78241026)'):
                    return
                if error_type:
                    await conn.execute("""INSERT INTO alerts(kind,details)
                        SELECT 'backup_failed',jsonb_build_object('error_type',$1::text)
                        WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='backup_failed' AND resolved_at IS NULL)""",error_type)
                else:
                    await conn.execute("UPDATE alerts SET resolved_at=now() WHERE kind='backup_failed' AND resolved_at IS NULL")
    except Exception:
        pass  # The backup result must survive reporting/DB failure; no secret logs.
    finally:
        if conn is not None:
            try:
                await conn.close(timeout=1)
            except Exception:
                conn.terminate()


async def backup_with_reporting(dsn,output):
    # Keep create_backup's read-only snapshot contract unchanged for library callers.
    try:
        result = await create_backup(dsn,output)
    except Exception as exc:
        await report_backup_result(dsn,type(exc).__name__)
        raise
    await report_backup_result(dsn)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    args = parser.parse_args()
    try:
        result = asyncio.run(backup_with_reporting(os.environ['DATABASE_URL'],args.output))
    except Exception as exc:
        # Database errors may contain row values; never dump tracebacks or DSNs.
        print('Backup failed ('+type(exc).__name__+'); no success claimed.',file=sys.stderr)
        return 1
    print(json.dumps({'status':'encrypted_backup_created','tables':len(result['tables']),
        'rows':sum(t['rows'] for t in result['tables'].values())}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
