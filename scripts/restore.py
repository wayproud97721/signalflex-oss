"""Restore ONLY to a new isolated database: python -m scripts.restore file.sfbak --new-database signalflex_restore_YYYYMMDD_unique."""
import argparse
import asyncio
import io
import json
import os
from pathlib import Path
import re
import sys
import asyncpg
from scripts.backup_common import read_archive, verified_migrations, columns, check_tables, manifest_tables


async def restore_backup(admin_dsn, archive_path, new_database):
    if not re.fullmatch(r'signalflex_restore_[a-z0-9_]{8,40}',new_database):
        raise ValueError('A unique signalflex_restore_ database name is required')
    manifest,payload = read_archive(archive_path)
    local = verified_migrations(manifest)
    tables = manifest_tables(manifest)
    admin = await asyncpg.connect(admin_dsn)
    try:
        if int(await admin.fetchval('SHOW server_version_num')) // 10000 != manifest['postgres_major']:
            raise ValueError('Restore requires the same PostgreSQL major version')
        # Must be absent; CREATE DATABASE itself also rejects a racing creator.
        if await admin.fetchval('SELECT 1 FROM pg_database WHERE datname=$1',new_database):
            raise ValueError('Restore destination already exists; it will not be modified')
        await admin.execute('CREATE DATABASE "'+new_database+'" TEMPLATE template0 ENCODING \'UTF8\'')
    finally:
        await admin.close()
    conn = await asyncpg.connect(admin_dsn,database=new_database)
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL DateStyle='ISO'; SET LOCAL IntervalStyle='postgres'; SET LOCAL TimeZone='UTC'; SET LOCAL bytea_output='hex'")
            await conn.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY,checksum text NOT NULL,applied_at timestamptz NOT NULL DEFAULT now())')
            for entry in manifest['migrations']:
                sql = local[entry['version']]['sql']
                if sql.startswith('BEGIN;') and sql.endswith('COMMIT;'):
                    sql = sql[len('BEGIN;'):-len('COMMIT;')]
                await conn.execute(sql)
                await conn.execute('INSERT INTO schema_migrations(version,checksum) VALUES($1,$2)',entry['version'],entry['checksum'])
            await check_tables(conn,tables)
            for table in tables:
                cols = await columns(conn,table)
                if cols != manifest['tables'][table]['columns']:
                    raise ValueError('Table column mismatch')
                result = await conn.copy_to_table(table,schema_name='public',columns=cols,
                    source=io.BytesIO(payload[table]),format='text',encoding='UTF8')
                if int(result.split()[-1]) != manifest['tables'][table]['rows']:
                    raise ValueError('Restored row count mismatch')
            identities = await conn.fetch("SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='public' AND is_identity='YES'")
            for row in identities:
                table,column = row['table_name'],row['column_name']
                if table not in tables or column not in manifest['tables'][table]['columns']:
                    raise ValueError('Unexpected identity column')
                maximum = await conn.fetchval('SELECT max("'+column.replace('"','""')+'") FROM "'+table+'"')
                saved = manifest.get('identities',{}).get(table)
                if not saved or saved['column'] != column:
                    raise ValueError('Identity sequence metadata missing')
                high_water = saved['high_water']
                if high_water is not None and (not isinstance(high_water,int) or high_water < 1):
                    raise ValueError('Invalid sequence metadata')
                maximum = max(value for value in (maximum,high_water) if value is not None) if maximum is not None or high_water is not None else None
                await conn.fetchval('SELECT setval(pg_get_serial_sequence($1,$2),$3,$4)',
                    'public.'+table,column,maximum if maximum is not None else 1,maximum is not None)
            # Restores are validation targets; they must never start forwarding automatically.
            await conn.execute("INSERT INTO app_settings(key,value) VALUES('enabled','false') ON CONFLICT(key) DO UPDATE SET value='false'")
            # Restoring an archive is never authorization to resume removal.
            await conn.execute("""UPDATE app_settings SET value='null'
                WHERE key IN ('cleanup_authorization_v1','group_cleanup_binding')""")
            await conn.execute("INSERT INTO app_settings(key,value) VALUES('external_effects_suspended','true') ON CONFLICT(key) DO UPDATE SET value='true'")
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('restore-tool','Restored encrypted snapshot into isolated database; forwarding disabled')")
    finally:
        await conn.close()
    return {'status':'restored_isolated','database':new_database,'forwarding_enabled':False,'external_effects_suspended':True,
        'source_rows':sum(t['rows'] for t in manifest['tables'].values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    parser.add_argument('--new-database',required=True)
    args = parser.parse_args()
    try:
        result = asyncio.run(restore_backup(os.environ['RESTORE_ADMIN_DSN'],args.archive,args.new_database))
    except Exception as exc:
        print('Restore failed ('+type(exc).__name__+'); existing databases were not overwritten. A newly created empty target may remain.',file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
