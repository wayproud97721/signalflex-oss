"""Owner-only manual Clear history.

Deletes the chosen kinds of history from the database for good. Work that is
still in flight or needs review is always kept: pending, sending or uncertain
deliveries and edits, messages captured in the last 24 hours, open alerts, running recovery scans and AI inputs that
are queued, processing, waiting for review or being sent. Settings, accounts,
sources, checkpoints and the team are never touched, and nothing already
posted in Telegram is changed.
"""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from signalflex.auth import require_owner
import asyncio
import json
from signalflex import retention
from signalflex.retention import prune_messages

router = APIRouter()

AI_FINISHED = ('delivered', 'rejected', 'failed')
# Messages captured in the last day are never cleared by hand. The messages
# table is also the duplicate guard for live events and the edit mapping, and
# a fresh album may not have its delivery row yet. After a day the recovery
# checkpoint is far past it and source edits are no longer followed, so a
# cleared message can never be captured or delivered again.
MESSAGE_FLOOR_DAYS = 1


class ClearHistory(BaseModel):
    activity: bool = False
    messages: bool = False
    ai: bool = False
    ai_costs: bool = False
    alerts: bool = False
    recovery: bool = False
    ai_inputs: bool = False
    ai_events: bool = False
    temp_files: bool = False


def _count(status):
    return int(status.split()[-1])


@router.get('/history/summary')
async def history_summary(request: Request):
    require_owner(request)
    row = await request.app.state.pool.fetchrow(
        """SELECT (SELECT count(*) FROM audit_events) AS activity,
        (SELECT count(*) FROM messages WHERE captured_at < now() - make_interval(days => $2)) AS messages,
        (SELECT count(*) FROM ai_jobs WHERE status = ANY($1::text[])) AS ai,
        (SELECT count(*) FROM ai_calls) AS ai_costs,
        (SELECT count(*) FROM alerts WHERE resolved_at IS NOT NULL) AS alerts,
        (SELECT count(*) FROM recovery_events WHERE finished_at IS NOT NULL) AS recovery,
        (SELECT count(*) FROM ai_jobs WHERE status = ANY($1::text[]) AND (image IS NOT NULL OR input_text IS NOT NULL)) AS ai_inputs,
        (SELECT count(*) FROM ai_connection_events) AS ai_events""",
        list(AI_FINISHED), MESSAGE_FLOOR_DAYS)
    temp = await asyncio.to_thread(retention.temp_files, 1 / 6)
    return {**dict(row), 'temp_files': temp['count'], 'storage': await storage(request.app.state.pool, temp)}


async def storage(pool, temp):
    tables = await pool.fetch("""SELECT c.relname AS name, pg_total_relation_size(c.oid) AS bytes
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind='r' AND n.nspname=current_schema() ORDER BY 2 DESC LIMIT 8""")
    status = await pool.fetchval("SELECT value FROM app_settings WHERE key='cleanup_status'")
    return {'database_bytes': await pool.fetchval('SELECT pg_database_size(current_database())'),
        'tables': [dict(r) for r in tables], 'temp_bytes': temp['bytes'],
        'last_cleanup': json.loads(status) if status else None,
        'policy': {'message_days': retention.MESSAGE_DAYS, 'log_days': retention.LOG_DAYS,
            'ai_days': 90, 'ai_image_hours': 6, 'temp_hours': retention.TEMP_MAX_AGE_HOURS,
            'interval_hours': retention.INTERVAL_SECONDS // 3600}}


@router.post('/history/cleanup-now')
async def cleanup_now(request: Request):
    """Run the automatic cleanup immediately (same rules as the scheduled run)."""
    require_owner(request)
    try:
        status = await retention.cleanup_all(request.app.state.pool, manual=True)
    except Exception as error:
        raise HTTPException(500, 'Cleanup failed: ' + type(error).__name__)
    await request.app.state.pool.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',
        request.state.principal['email'], 'cleanup_run_now')
    return status


@router.post('/history/clear')
async def clear_history(body: ClearHistory, request: Request):
    require_owner(request)
    chosen = [name for name, value in body.model_dump().items() if value]
    if not chosen:
        raise HTTPException(422, 'Choose at least one kind of history to clear')
    pool = request.app.state.pool
    removed = {}
    if body.messages:
        removed['messages'] = await prune_messages(pool, days=MESSAGE_FLOOR_DAYS)
    async with pool.acquire() as conn:
        async with conn.transaction():
            if body.ai:
                removed['ai'] = _count(await conn.execute(
                    'DELETE FROM ai_jobs WHERE status = ANY($1::text[])', list(AI_FINISHED)))
            if body.ai_costs:
                removed['ai_costs'] = _count(await conn.execute('DELETE FROM ai_calls'))
            if body.alerts:
                old = [r['id'] for r in await conn.fetch('SELECT id FROM alerts WHERE resolved_at IS NOT NULL')]
                if old:
                    await conn.execute('DELETE FROM alert_notifications WHERE alert_id = ANY($1::bigint[])', old)
                    await conn.execute('DELETE FROM alerts WHERE id = ANY($1::bigint[])', old)
                removed['alerts'] = len(old)
            if body.recovery:
                removed['recovery'] = _count(await conn.execute(
                    'DELETE FROM recovery_events WHERE finished_at IS NOT NULL'))
            if body.ai_inputs:
                # Stored text and images of finished AI jobs; the result and signal fields stay.
                removed['ai_inputs'] = _count(await conn.execute(
                    """UPDATE ai_jobs SET input_text=NULL,image=NULL,image_mime=NULL,image_sha256=NULL
                    WHERE status = ANY($1::text[]) AND (image IS NOT NULL OR input_text IS NOT NULL)""", list(AI_FINISHED)))
            if body.ai_events:
                removed['ai_events'] = _count(await conn.execute('DELETE FROM ai_connection_events'))
            if body.activity:
                removed['activity'] = _count(await conn.execute('DELETE FROM audit_events'))
            # One line always remains, so the log shows when and what was cleared.
            await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',
                request.state.principal['email'], 'history_cleared:' + ','.join(chosen))
    if body.temp_files:
        # Only leftovers older than 10 minutes, so files in active use stay.
        removed['temp_files'] = (await asyncio.to_thread(retention.temp_files, 1 / 6, delete=True))['count']
    return {'cleared': chosen, 'removed': removed}
