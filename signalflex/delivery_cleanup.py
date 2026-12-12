"""Owner-only manual cleanup of the Delivery queue.

Removes finished queue items (sent, failed, incomplete or skipped) together
with their source message, edit jobs and revisions, the same way the scheduled
retention does. Work in flight or needing review is never touched: pending,
sending and uncertain items stay, and so does any message that still has one.
The messages table is the duplicate guard, so by default items from the last
24 hours stay (see history.MESSAGE_FLOOR_DAYS). "Including today"
(older_than_days=0) also removes recent items, but only once they are at least
10 minutes old and every collector checkpoint for the source is already past
them, so recovery can never fetch and send them again.
Nothing already posted in Telegram is changed.
"""
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from signalflex.auth import require_owner
from signalflex.history import MESSAGE_FLOOR_DAYS
from signalflex.retention import BATCH, OPEN_STATES

router = APIRouter()

KINDS = {'delivered': ('delivered',), 'failed': ('failed', 'incomplete'), 'skipped': ('skipped',)}
# Pending or sending for longer than this is shown as stuck (never deleted).
STUCK_MINUTES = 30
# "Including today": minimum age and checkpoint guard.
TODAY_FLOOR_MINUTES = 10


class QueueCleanup(BaseModel):
    kinds: list[Literal['delivered', 'failed', 'skipped']] = Field(min_length=1)
    older_than_days: int = Field(default=MESSAGE_FLOOR_DAYS, ge=0, le=365)


def _statuses(kinds):
    return sorted({s for k in kinds for s in KINDS[k]})


_MATCH = """FROM messages m WHERE m.captured_at < now() - make_interval(days => $1)
    AND m.captured_at < now() - make_interval(mins => """ + str(TODAY_FLOOR_MINUTES) + """)
    AND ($1 > 0 OR NOT EXISTS (SELECT 1 FROM account_sources x WHERE x.source_id=m.source_id
        AND NOT EXISTS (SELECT 1 FROM checkpoints c WHERE c.account_id=x.account_id
            AND c.source_id=m.source_id AND c.last_message_id >= m.telegram_message_id)))
    AND EXISTS (SELECT 1 FROM deliveries d WHERE d.message_id=m.id)
    AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.message_id=m.id AND NOT (d.status = ANY($2::text[])))
    AND NOT EXISTS (SELECT 1 FROM edit_jobs j WHERE j.message_id=m.id AND j.status = ANY($3::text[]))"""


async def prune_queue(pool, statuses, days, *, batch=BATCH):
    removed = 0
    while True:
        async with pool.acquire() as conn:
            async with conn.transaction():
                ids = [r['id'] for r in await conn.fetch(
                    'SELECT m.id ' + _MATCH + ' ORDER BY m.id LIMIT $4 FOR UPDATE SKIP LOCKED',
                    days, list(statuses), list(OPEN_STATES), batch)]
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


@router.get('/deliveries/cleanup-summary')
async def cleanup_summary(request: Request, older_than_days: int = MESSAGE_FLOOR_DAYS):
    require_owner(request)
    days = max(0, min(older_than_days, 365))
    pool = request.app.state.pool
    counts = {k: await pool.fetchval('SELECT count(*) ' + _MATCH, days, list(v), list(OPEN_STATES))
              for k, v in KINDS.items()}
    kept = await pool.fetchrow("""SELECT count(*) FILTER (WHERE status IN ('pending','sending')) AS in_flight,
        count(*) FILTER (WHERE status IN ('pending','sending') AND coalesce(claimed_at,next_attempt_at) < now() - make_interval(mins => $1)) AS stuck,
        count(*) FILTER (WHERE status='uncertain') AS uncertain FROM deliveries""", STUCK_MINUTES)
    return {'older_than_days': days, 'floor_days': MESSAGE_FLOOR_DAYS, 'removable': counts, 'kept': dict(kept),
            'stuck_minutes': STUCK_MINUTES}


@router.post('/deliveries/cleanup')
async def cleanup_queue(body: QueueCleanup, request: Request):
    require_owner(request)
    pool = request.app.state.pool
    removed = await prune_queue(pool, _statuses(body.kinds), body.older_than_days)
    await pool.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)', request.state.principal['email'],
                       f"delivery_queue_cleanup:{','.join(sorted(body.kinds))}:{body.older_than_days}d:{removed}")
    return {'removed': removed, 'kinds': sorted(body.kinds), 'older_than_days': body.older_than_days}
