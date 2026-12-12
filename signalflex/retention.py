"""Count or archive only settled raw work. No Telegram client is used here."""
import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

BATCH = 500
INTERVAL_SECONDS = 6 * 3600
OPEN_STATES = ('pending', 'sending', 'uncertain')
TEMP_DIRECTORY = re.compile(r'signalflex-[a-z0-9_]{8}')
TEMP_MAX_AGE_HOURS = 12
CLEANUP_LOCK = 78241047


class CleanupPolicy(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    interval_hours: Literal[6, 12] = 6
    age_hours: int = Field(default=12, ge=12, le=168)
    server_dry_run: bool = True
    group_enabled: bool = True
    group_dry_run: bool = True


async def policy(pool):
    raw = await pool.fetchval("SELECT value FROM app_settings WHERE key='cleanup_policy'")
    parsed = CleanupPolicy.model_validate_json(raw) if raw else CleanupPolicy()
    if parsed.server_dry_run and parsed.group_dry_run:
        return parsed
    # Disregard legacy flags, restored configurations and stale approval
    # records. A separate owner confirmation is bound to this database and
    # the precise saved policy. No approval is generated at startup.
    approved = await pool.fetchval('''SELECT EXISTS (
        SELECT 1 FROM app_settings a
        WHERE a.key='cleanup_authorization_v1'
          AND a.value=current_database() || '/' ||
              (SELECT oid::text FROM pg_database WHERE datname=current_database()) || '/' || $1::text
          AND NOT EXISTS (SELECT 1 FROM app_settings WHERE key='external_effects_suspended' AND value='true')
    )''', parsed.model_dump_json())
    if approved is not True:
        return parsed.model_copy(update={'server_dry_run': True, 'group_dry_run': True})
    return parsed


# A delivery reaching the age threshold can still need its separate Main
# receipt review. A dry run of that review never marks a row as complete.
_MESSAGES = """
SELECT m.id FROM messages m
WHERE m.captured_at < now() - make_interval(hours=>$1)
AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.message_id=m.id AND (
    d.status NOT IN ('delivered','skipped')
    OR greatest(d.delivered_at,d.last_synced_at) >= now() - make_interval(hours=>$1)
    OR (d.status='delivered' AND d.sender_type='bot' AND d.routing_id IS NULL
        AND d.destination_peer_id=$2 AND cardinality(d.destination_message_ids)>0
        AND d.delivered_at>now()-interval '46 hours' AND d.cleanup_status IS DISTINCT FROM 'deleted'
        AND d.cleanup_status IS DISTINCT FROM 'kept')))
AND NOT EXISTS (SELECT 1 FROM edit_jobs j WHERE j.message_id=m.id AND (
    j.status NOT IN ('synced','superseded') OR j.synced_at>=now()-make_interval(hours=>$1)))
AND NOT EXISTS (SELECT 1 FROM message_revisions r WHERE r.message_id=m.id
    AND r.created_at>=now()-make_interval(hours=>$1) AND r.revision>1)
"""

# Protect parents of open revisions, including a replay of a replay.
_AI_JOBS = """
WITH RECURSIVE protected(id,root_job_id,parent_job_id) AS (
    SELECT id,root_job_id,parent_job_id FROM ai_jobs
    WHERE status NOT IN ('delivered','rejected')
       OR greatest(created_at,updated_at,delivered_at,original_delivered_at)>=now()-make_interval(hours=>$1)
       OR original_status IN ('sending','uncertain','failed')
       OR (standardized_output AND source_id IS NULL AND status='delivered' AND original_status='pending')
       OR (status='delivered' AND destination_peer_id=$2
           AND cardinality(destination_message_ids)>0 AND extraction->>'kind'='other'
           AND delivered_at>now()-interval '46 hours'
           AND cleanup_status IS DISTINCT FROM 'kept' AND cleanup_status IS DISTINCT FROM 'deleted')
    UNION
    SELECT a.id,a.root_job_id,a.parent_job_id FROM ai_jobs a JOIN protected p
        ON a.id=p.root_job_id OR a.id=p.parent_job_id
)
SELECT id FROM ai_jobs a WHERE NOT EXISTS(SELECT 1 FROM protected p WHERE p.id=a.id)
"""


async def _delete_messages(conn, ids):
    for table in ('edit_jobs', 'deliveries', 'message_revisions'):
        await conn.execute(f'DELETE FROM {table} WHERE message_id=ANY($1::bigint[])', ids)
    await conn.execute('DELETE FROM messages WHERE id=ANY($1::bigint[])', ids)


async def main_peer(conn, rules):
    if rules.group_enabled:
        peer = await conn.fetchval("SELECT value FROM app_settings WHERE key='destination'")
        if peer:
            return int(peer)
    return None


async def prune_messages(pool, *, days, batch=BATCH):
    """Explicit owner history clear, with its separate 24-hour floor."""
    async with pool.acquire() as conn, conn.transaction(isolation='repeatable_read'):
        await conn.execute('SELECT pg_advisory_xact_lock($1)', CLEANUP_LOCK)
        peer = await main_peer(conn, await policy(conn))
        ids = [r['id'] for r in await conn.fetch(_MESSAGES, days*24, peer)]
        for i in range(0, len(ids), batch):
            await _delete_messages(conn, ids[i:i+batch])
        return len(ids)


async def _sweep(conn, rules, *, batch=BATCH):
    age = rules.age_hours
    peer = await main_peer(conn, rules)
    counts = {}
    if not rules.server_dry_run:
        from signalflex.signal_ledger import backfill
        await backfill(conn)
    # A single snapshot and transaction spans every batch, category and
    # archival trigger. A concurrent delivery or failed roll-up aborts it.
    for name, sql in [('messages', _MESSAGES), ('ai_jobs', _AI_JOBS)]:
        ids = [r['id'] for r in await conn.fetch(sql, age, peer)]
        counts[name] = len(ids)
        if name == 'messages':
            for table in ('deliveries', 'message_revisions', 'edit_jobs'):
                counts[table] = await conn.fetchval(
                    f'SELECT count(*) FROM {table} WHERE message_id=ANY($1::bigint[])', ids)
        if rules.server_dry_run:
            continue
        for i in range(0, len(ids), batch):
            part = ids[i:i+batch]
            if name == 'messages':
                await _delete_messages(conn, part)
            else:
                await conn.execute('DELETE FROM ai_jobs WHERE id=ANY($1::bigint[])', part)
    expired = "FROM signal_ledger WHERE delivered_at<now()-interval '30 days'"
    counts['ledger'] = await conn.fetchval('SELECT count(*) ' + expired)
    if not rules.server_dry_run:
        await conn.execute('DELETE ' + expired)
    return counts


async def prune(pool, *, batch=BATCH, force_preview=False):
    async with pool.acquire() as conn, conn.transaction(isolation='repeatable_read'):
        if not await conn.fetchval('SELECT pg_try_advisory_xact_lock($1)', CLEANUP_LOCK):
            raise RuntimeError('Cleanup is already running')
        rules = await policy(conn)
        if force_preview:
            rules = rules.model_copy(update={'server_dry_run': True})
        return rules, await _sweep(conn, rules, batch=batch)


def _size(path):
    if os.path.isfile(path) or os.path.islink(path):
        return os.lstat(path).st_size
    total = 0
    for folder, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def temp_files(max_age_hours=TEMP_MAX_AGE_HOURS, *, delete=False, root=None):
    """Media downloads and AI image work use short-lived temp folders that are
    removed when the work ends. A crash or forced restart can leave one behind;
    this finds (and with delete=True removes) leftovers older than the limit.
    Returns {'count', 'bytes'}."""
    root = root or tempfile.gettempdir()
    cutoff = time.time() - max_age_hours * 3600
    count = size = 0
    try:
        names = os.listdir(root)
    except OSError:
        return {'count': 0, 'bytes': 0}
    for name in names:
        if not TEMP_DIRECTORY.fullmatch(name):
            continue
        path = os.path.join(root, name)
        try:
            if os.path.islink(path) or not os.path.isdir(path) or os.lstat(path).st_mtime > cutoff:
                continue
            # Neither application scratch path contains subdirectories, links
            # or backup archives. Skip the folder if any entry is unexpected.
            if any(not entry.is_file(follow_symlinks=False) or entry.stat().st_mtime > cutoff
                   or entry.name.lower().endswith(('.dump','.sql','.tar','.zip','.gz','.bak','.backup','.enc'))
                   for entry in os.scandir(path)):
                continue
            bytes_ = _size(path)
            if delete:
                shutil.rmtree(path)
            count += 1
            size += bytes_
        except OSError:
            continue
    return {'count': count, 'bytes': size}


async def record_status(pool, *, counts=None, dry_run=True, error=None, manual=False):
    status = {'at': time.time(), 'ok': error is None, 'manual': manual, 'dry_run': dry_run,
              'counts': counts or {}, 'removed': {} if dry_run else counts or {}, 'error': error}
    await pool.execute("""INSERT INTO app_settings(key,value) VALUES('cleanup_status',$1)
        ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""", json.dumps(status))
    return status


async def cleanup_all(pool, *, manual=False):
    try:
        rules, counts = await prune(pool, force_preview=manual)
        counts['temp_files'] = (await asyncio.to_thread(
            temp_files, rules.age_hours, delete=not rules.server_dry_run))['count']
    except asyncio.CancelledError:
        raise
    except Exception as error:
        await record_status(pool, error=type(error).__name__, manual=manual)
        raise
    return await record_status(pool, counts=counts, dry_run=rules.server_dry_run, manual=manual)


async def run_retention(pool, *, first_delay=30, interval=INTERVAL_SECONDS):
    await asyncio.sleep(first_delay)
    while True:
        try:
            rules = await policy(pool)
            last = await pool.fetchval("SELECT value FROM app_settings WHERE key='cleanup_status'")
            status = json.loads(last) if last else {}
            if 'dry_run' not in status or time.time()-status['at'] >= rules.interval_hours*3600:
                await cleanup_all(pool)
        except asyncio.CancelledError:
            raise
        except Exception:
            # A cleanup error is recorded separately and cannot stop forwarding.
            pass
        await asyncio.sleep(min(interval, 300))
