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
    temp = await asyncio.to_thread(retention.temp_files, (await retention.policy(request.app.state.pool)).age_hours)
    return {**dict(row), 'temp_files': temp['count'], 'storage': await storage(request.app.state.pool, temp)}


async def storage(pool, temp):
    tables = await pool.fetch("""SELECT c.relname AS name, pg_total_relation_size(c.oid) AS bytes
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind='r' AND n.nspname=current_schema() ORDER BY 2 DESC LIMIT 8""")
    status = await pool.fetchval("SELECT value FROM app_settings WHERE key='cleanup_status'")
    group = await pool.fetchval("SELECT value FROM app_settings WHERE key='group_cleanup_status'")
    return {'database_bytes': await pool.fetchval('SELECT pg_database_size(current_database())'),
        'tables': [dict(r) for r in tables], 'temp_bytes': temp['bytes'],
        'last_cleanup': json.loads(status) if status else None,
        'last_group_cleanup': json.loads(group) if group else None,
        'policy': (await retention.policy(pool)).model_dump()}


class CleanupChoice(retention.CleanupPolicy):
    confirm_server: bool = False
    confirm_main: bool = False

    def confirmed_policy(self):
        if not self.server_dry_run and not self.confirm_server:
            raise HTTPException(409, 'Confirm scheduled server cleanup separately.')
        if not self.group_dry_run and (not self.confirm_main or not self.group_enabled):
            raise HTTPException(409, 'Confirm scheduled Main cleanup separately.')
        return retention.CleanupPolicy(**self.model_dump(exclude={'confirm_server', 'confirm_main'}))


@router.put('/history/cleanup-policy')
async def update_cleanup_policy(body: CleanupChoice, request: Request):
    require_owner(request)
    rules = body.confirmed_policy()
    pool = request.app.state.pool
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock($1)', retention.CLEANUP_LOCK)
        activate = not rules.server_dry_run or not rules.group_dry_run
        if activate and await conn.fetchval(
                "SELECT value FROM app_settings WHERE key='external_effects_suspended'") == 'true':
            raise HTTPException(409, 'Cleanup cannot be activated on a suspended installation.')
        binding = None
        if not rules.group_dry_run:
            from signalflex.ai_engine import destination
            current = await destination(conn)
            if not current or await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM destination_routes WHERE peer_id=$1)", current[1]):
                raise HTTPException(409, 'Verify Main and the delivery bot first. Extra destinations are excluded.')
            bot, peer, thread = current
            binding = [bot['id'], peer, thread]
        payload = rules.model_dump_json()
        await conn.executemany('''INSERT INTO app_settings(key,value) VALUES($1,$2)
            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value''',
            [('cleanup_policy', payload), ('group_cleanup_binding', json.dumps(binding))])
        await conn.execute('''INSERT INTO app_settings(key,value)
            SELECT 'cleanup_authorization_v1', CASE WHEN $1::boolean THEN current_database() || '/' ||
              (SELECT oid::text FROM pg_database WHERE datname=current_database()) || '/' || $2::text
              ELSE 'dry_run' END
            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value''', activate, payload)
        await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",
            f'cleanup_policy:server_preview={rules.server_dry_run}:group_preview={rules.group_dry_run}:main={rules.group_enabled}')
    return rules.model_dump()


@router.post('/history/group-preview')
async def preview_group_cleanup(request: Request):
    require_owner(request)
    from signalflex.chatter_cleanup import preview
    return await preview(request.app.state.pool, getattr(request.app.state.runtime, 'clients', {}))


@router.post('/history/cleanup-now')
async def cleanup_now(request: Request):
    """Preview the scheduled eligibility rules without any deletion, even after activation."""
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
