"""Nightly retention, as chosen by the owner on 2026-11-25.

Message and delivery history is kept for 90 days. Scan logs and resolved
alerts are kept for 30 days. AI history follows the AI engine's own rules
(images erased 6 hours after a job finishes) and leftover temp files from a
crash are removed after 6 hours. Every run is recorded in app_settings
'cleanup_status' so the dashboard can show that cleanup really ran. Anything still in flight or needing review
(pending, sending or uncertain deliveries and edits, open alerts) is never
deleted, and audit events and settings are not touched.
"""
import asyncio
import json
import os
import shutil
import tempfile
import time

MESSAGE_DAYS = 90
LOG_DAYS = 30
BATCH = 500
INTERVAL_SECONDS = 6 * 3600
OPEN_STATES = ('pending', 'sending', 'uncertain')


async def prune_messages(pool, *, days, batch=BATCH):
    """Delete finished messages captured more than `days` ago, with their
    deliveries, edit jobs and revisions. In-flight or uncertain work is kept.
    The owner's manual Clear history uses a 1-day floor (see history.py)."""
    removed = 0
    while True:
        async with pool.acquire() as conn:
            async with conn.transaction():
                ids = await conn.fetch(
                    """SELECT m.id FROM messages m
                    WHERE m.captured_at < now() - make_interval(days => $1)
                    AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.message_id=m.id AND d.status = ANY($2::text[]))
                    AND NOT EXISTS (SELECT 1 FROM edit_jobs j WHERE j.message_id=m.id AND j.status = ANY($2::text[]))
                    ORDER BY m.id LIMIT $3 FOR UPDATE SKIP LOCKED""",
                    days, list(OPEN_STATES), batch)
                ids = [r['id'] for r in ids]
                if not ids:
                    break
                await conn.execute('DELETE FROM edit_jobs WHERE message_id = ANY($1::bigint[])', ids)
                await conn.execute('DELETE FROM deliveries WHERE message_id = ANY($1::bigint[])', ids)
                await conn.execute('DELETE FROM message_revisions WHERE message_id = ANY($1::bigint[])', ids)
                await conn.execute('DELETE FROM messages WHERE id = ANY($1::bigint[])', ids)
                removed += len(ids)
        if len(ids) < batch:
            break
    return removed


async def prune(pool, *, message_days=MESSAGE_DAYS, log_days=LOG_DAYS, batch=BATCH):
    """Delete expired rows in small batches; return the counts deleted."""
    removed = {'messages': await prune_messages(pool, days=message_days, batch=batch), 'recovery_events': 0, 'alerts': 0}
    removed['recovery_events'] = int((await pool.execute(
        "DELETE FROM recovery_events WHERE finished_at < now() - make_interval(days => $1)", log_days)).split()[-1])
    async with pool.acquire() as conn:
        async with conn.transaction():
            old = [r['id'] for r in await conn.fetch(
                "SELECT id FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at < now() - make_interval(days => $1)",
                log_days)]
            if old:
                await conn.execute('DELETE FROM alert_notifications WHERE alert_id = ANY($1::bigint[])', old)
                await conn.execute('DELETE FROM alerts WHERE id = ANY($1::bigint[])', old)
            removed['alerts'] = len(old)
    return removed


TEMP_PREFIXES = ('signalflex-', 'tmp')
TEMP_MAX_AGE_HOURS = 6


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
        if not name.startswith(TEMP_PREFIXES):
            continue
        path = os.path.join(root, name)
        try:
            if os.lstat(path).st_mtime > cutoff:
                continue
            bytes_ = _size(path)
            if delete:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.unlink(path)
            count += 1
            size += bytes_
        except OSError:
            continue
    return {'count': count, 'bytes': size}


async def record_status(pool, *, removed=None, error=None, manual=False):
    status = {'at': time.time(), 'ok': error is None, 'manual': manual, 'removed': removed or {}, 'error': error}
    await pool.execute("""INSERT INTO app_settings(key,value) VALUES('cleanup_status',$1)
        ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""", json.dumps(status))
    return status


async def cleanup_all(pool, *, manual=False):
    """The full automatic cleanup: retention, AI history/images and temp files."""
    from signalflex import ai_connections, ai_engine
    try:
        removed = await prune(pool)
        removed['ai_jobs'] = await ai_engine.prune(pool)
        await ai_connections.prune(pool)
        removed['temp_files'] = (await asyncio.to_thread(temp_files, delete=True))['count']
    except asyncio.CancelledError:
        raise
    except Exception as error:
        await record_status(pool, error=type(error).__name__, manual=manual)
        raise
    return await record_status(pool, removed=removed, manual=manual)


async def run_retention(pool, *, first_delay=300, interval=INTERVAL_SECONDS):
    await asyncio.sleep(first_delay)
    while True:
        try:
            await cleanup_all(pool)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Retention must never stop forwarding; the error is recorded for the
            # dashboard and the next cycle retries.
            pass
        await asyncio.sleep(interval)
