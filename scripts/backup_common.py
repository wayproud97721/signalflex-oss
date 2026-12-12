"""Versioned, authenticated SignalFlex data archives with bounded memory use."""
from signalflex.migrate import migration_checksums
from signalflex.migration_compat import LEGACY_PILOTX, legacy_migrations
import hashlib
import io
import json
import os
from pathlib import Path
import zipfile
from cryptography.fernet import Fernet

FORMAT = 'signalflex-logical-v1'
MAX_BYTES = 256 * 1024 * 1024
TABLES = ('team_users','accounts','sources','recovery_runs','recovery_events','account_sources','checkpoints','messages','destination_routes','deliveries',
    'message_revisions','edit_jobs',
    'alerts','audit_events','alert_notifications','app_settings','account_sessions','account_assignments','team_invites',
    'infra_samples','ai_jobs','ai_usage','ai_source_checkpoints',
    'ai_connections','ai_calls','ai_connection_events')
TABLES += ('pilotx_export_activation','pilotx_export_receipts',
    'pilotx_export_identities','pilotx_ai_export_receipts')
TABLES += ('auth_sessions', 'direct_media_policies', 'ai_examples', 'signal_ledger', 'daily_summary_runs',
           'stats_messages','stats_deliveries','stats_edit_jobs','stats_ai_jobs','stats_ai_calls','ai_source_drops')


def backup_cipher():
    return Fernet(os.environ['BACKUP_ENCRYPTION_KEY'].encode())


def local_migrations(directory=None):
    root = Path(directory or os.environ.get('MIGRATIONS_DIR') or Path(__file__).resolve().parents[1] / 'migrations')
    result = {}
    for path in sorted(root.glob('[0-9]*.sql')):
        raw = path.read_bytes()
        result[path.name] = {'checksum':migration_checksums(raw)[0],'accepted':migration_checksums(raw)[1],'sql':raw.decode('utf-8').strip()}
    if not result:
        raise ValueError('No trusted local migrations found')
    return result


def verified_migrations(manifest, directory=None):
    local = local_migrations(directory)
    applied = manifest['migrations']
    if any(entry['version'] in LEGACY_PILOTX for entry in applied):
        local = legacy_migrations(local)
    if not applied or len(applied) != len({m['version'] for m in applied}):
        raise ValueError('Invalid migration manifest')
    for entry in applied:
        if entry['version'] not in local or entry['checksum'] not in local[entry['version']]['accepted']:
            raise ValueError('Archive schema does not match trusted local migrations')
    if [m['version'] for m in applied] != sorted(local)[:len(applied)]:
        raise ValueError('Archive migration chain is incomplete')
    return local


# Explicit trusted schema history; ordered TABLES preserves foreign-key dependencies.
TABLE_INTRODUCED = {name: 1 for name in TABLES}
TABLE_INTRODUCED.update(pilotx_export_activation=37, pilotx_export_receipts=37,
    pilotx_export_identities=38, pilotx_ai_export_receipts=38)
TABLE_INTRODUCED.update(alert_notifications=3, app_settings=4, account_sessions=4,
    team_users=10, account_assignments=10, team_invites=10,
    message_revisions=13, edit_jobs=13, recovery_runs=18, recovery_events=18, infra_samples=22,
    ai_jobs=26, ai_usage=26, ai_source_checkpoints=27,
    ai_connections=28, ai_calls=28, ai_connection_events=28, destination_routes=36,
    auth_sessions=40, direct_media_policies=42, ai_examples=43, signal_ledger=46, daily_summary_runs=46,
    stats_messages=47, stats_deliveries=47, stats_edit_jobs=47, stats_ai_jobs=47, stats_ai_calls=47, ai_source_drops=48)


def manifest_tables(manifest):
    verified_migrations(manifest)
    latest = int(manifest['migrations'][-1]['version'].split('_')[0])
    introduced = TABLE_INTRODUCED
    if any(entry['version'] in LEGACY_PILOTX for entry in manifest['migrations']):
        introduced = dict(TABLE_INTRODUCED, destination_routes=10**9,
                          pilotx_export_activation=36, pilotx_export_receipts=36,
                          pilotx_export_identities=37, pilotx_ai_export_receipts=37)
    return tuple(name for name in TABLES if introduced[name] <= latest)


async def columns(conn, table):
    return [r['column_name'] for r in await conn.fetch('''SELECT column_name FROM information_schema.columns
        WHERE table_schema='public' AND table_name=$1 ORDER BY ordinal_position''',table)]


async def check_tables(conn, tables=TABLES):
    actual = {r['table_name'] for r in await conn.fetch("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")}
    if actual != set(tables) | {'schema_migrations'}:
        raise ValueError('Database is not the supported SignalFlex schema; refusing incomplete backup/restore')


def read_archive(path):
    path = Path(path)
    if path.stat().st_size > MAX_BYTES * 2:
        raise ValueError('Encrypted archive exceeds size limit')
    clear = backup_cipher().decrypt(path.read_bytes())
    if len(clear) > MAX_BYTES:
        raise ValueError('Archive exceeds size limit')
    archive = zipfile.ZipFile(io.BytesIO(clear))
    names = archive.namelist()
    if names.count('manifest.json') != 1:
        raise ValueError('Missing or duplicate manifest')
    if sum(member.file_size for member in archive.infolist()) > MAX_BYTES:
        raise ValueError('Expanded archive exceeds size limit')
    manifest = json.loads(archive.read('manifest.json'))
    tables = manifest_tables(manifest)
    expected = {'manifest.json'} | {name+'.copy' for name in tables}
    if len(names) != len(expected) or set(names) != expected:
        raise ValueError('Unexpected archive members')
    if manifest.get('format') != FORMAT or set(manifest.get('tables',{})) != set(tables):
        raise ValueError('Unsupported backup format')
    payload = {}
    for table in tables:
        data = archive.read(table+'.copy')
        if hashlib.sha256(data).hexdigest() != manifest['tables'][table]['sha256']:
            raise ValueError('Backup content checksum failed')
        payload[table] = data
    return manifest,payload
