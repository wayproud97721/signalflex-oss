"""Apply versioned SQL migrations using a dedicated PostgreSQL connection."""
import asyncio
import hashlib
import os
from pathlib import Path
import asyncpg
from signalflex.migration_compat import LEGACY_PILOTX

def migration_checksums(raw):
    canonical=raw.replace(b'\r\n',b'\n')
    # Accept historic raw hashes from both Git line-ending representations.
    variants={raw,canonical,canonical.replace(b'\n',b'\r\n')}
    return hashlib.sha256(canonical).hexdigest(), {hashlib.sha256(value).hexdigest() for value in variants}

async def migrate():
    conn = await asyncpg.connect(os.environ['DATABASE_URL'])
    try:
        await conn.execute('SELECT pg_advisory_lock(78241021)')
        await conn.execute('CREATE TABLE IF NOT EXISTS schema_migrations (version text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())')
        applied_names = await conn.fetch('SELECT version FROM schema_migrations')
        if any(row['version'] in LEGACY_PILOTX for row in applied_names):
            raise RuntimeError('Legacy PilotX numbering: review scripts.migrate_pilotx_numbering before migration')
        directory = Path(os.environ.get('MIGRATIONS_DIR', str(Path(__file__).resolve().parent.parent / 'migrations')))
        files = sorted(directory.glob('[0-9]*.sql'))
        if not files:
            raise RuntimeError('No migrations found')
        for path in files:
            raw = path.read_bytes()
            checksum, accepted = migration_checksums(raw)
            sql = raw.decode('utf-8').strip()
            if sql.startswith('BEGIN;') and sql.endswith('COMMIT;'):
                sql = sql[len('BEGIN;'):-len('COMMIT;')]
            async with conn.transaction():
                existing = await conn.fetchval('SELECT checksum FROM schema_migrations WHERE version=$1', path.name)
                if existing is not None:
                    if existing not in accepted:
                        raise RuntimeError(f'Migration changed: {path.name}')
                    continue
                await conn.execute(sql)
                await conn.execute('INSERT INTO schema_migrations(version,checksum) VALUES($1,$2)', path.name, checksum)
    finally:
        await conn.close()

if __name__ == '__main__':
    asyncio.run(migrate())
