from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool, StrictInt
import asyncpg
import json
from typing import Literal
from signalflex.delivery_bot import delivery_bot_configuration
from signalflex.onboarding import paused_configuration, live_configuration, validate_source
from signalflex.auth import require_owner,require_account,require_account_owner,visible_account_ids
from pydantic import AwareDatetime

router = APIRouter()

async def original_route_verified(conn, row):
    if row.get('routing_id') is not None:
        from signalflex.routing import assert_route
        from signalflex.delivery import PermanentFailure
        source_id = await conn.fetchval('SELECT source_id FROM messages WHERE id=$1',row['message_id'])
        try:
            await assert_route(conn,row['routing_id'],row['destination_peer_id'],row['destination_thread_id'],source_id)
            return True
        except PermanentFailure:
            return False
    bot = await delivery_bot_configuration(conn)
    destination = await conn.fetchval("SELECT value FROM app_settings WHERE key='destination'")
    thread = await conn.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
    binding = await conn.fetchval("SELECT value FROM app_settings WHERE key='delivery_bot_destination_verified'")
    try:
        thread = int(thread) if thread is not None else None
        expected = {'bot_id': bot['id'], 'peer_id': row['destination_peer_id']}
        if thread is not None:
            expected['thread_id'] = thread
        return bool(bot and int(destination) == row['destination_peer_id']
                    and thread == row['destination_thread_id']
                    and json.loads(binding or '{}') == expected)
    except (ValueError, TypeError, KeyError):
        return False

async def require_replay_eligible(conn,row):
    if row['last_error']=='Fresh start; automatic replay prohibited':
        raise HTTPException(409,'This delivery was retired by a fresh start; historical replay is prohibited')
    eligible=await conn.fetchval('''SELECT (s.start_after_message_id IS NULL OR m.telegram_message_id>s.start_after_message_id)
        AND (s.start_after_at IS NULL OR m.posted_at>=s.start_after_at)
        FROM messages m JOIN sources s ON s.id=m.source_id WHERE m.id=$1''',row['message_id'])
    if eligible is not True:
        raise HTTPException(409,'This signal precedes the source fresh-start cutoff; historical replay is prohibited')

async def require_source(request,source_id,mutate=False):
    scope=await visible_account_ids(request)
    if scope is None:
        return
    rows=await request.app.state.pool.fetch('SELECT account_id FROM account_sources WHERE source_id=$1',source_id)
    mapped={r['account_id'] for r in rows}
    if not mapped.intersection(scope) or (mutate and not mapped.issubset(scope)):
        raise HTTPException(403,'Source permission required; shared source changes require owner permission')

MEDIA_KIND_SQL = """CASE WHEN m.media_reference IS NULL THEN 'text'
    WHEN pg_input_is_valid(m.media_reference,'jsonb') THEN CASE
        WHEN m.media_reference::jsonb->>'kind' IN ('photo','document','album') THEN m.media_reference::jsonb->>'kind'
        WHEN m.media_reference::jsonb->>'category' IN ('poll','dice') THEN m.media_reference::jsonb->>'category'
        ELSE 'unsupported' END
    ELSE 'unsupported' END"""


# Both lists expose scoped metadata only. History keeps every route for the
# boundary message together. The queue has a unique delivery cursor instead.
MediaFilter = Literal['text', 'photo', 'document', 'album', 'poll', 'dice', 'unsupported']


@router.get('/history')
async def history(request: Request, before: int | None = None, source: int | None = None,
                  status: str | None = None, account: int | None = None,
                  posted_from: AwareDatetime | None = None, posted_before: AwareDatetime | None = None,
                  destination: int | None = None, media: bool | None = None,
                  edit_status: str | None = None, media_kind: MediaFilter | None = None,
                  group: Literal['main'] | int | None = None, search: str | None = None,
                  with_outcomes: bool = False, thread: int | None = None):
    return await _records(request, False, before, source, status, account, posted_from,
                          posted_before, destination, media, edit_status, media_kind, group, search, with_outcomes, thread)


@router.get('/deliveries')
async def deliveries(request: Request, status: str | None = None, before: int | None = None,
                     source: int | None = None, account: int | None = None,
                     posted_from: AwareDatetime | None = None, posted_before: AwareDatetime | None = None,
                     destination: int | None = None, media: bool | None = None,
                     edit_status: str | None = None, media_kind: MediaFilter | None = None,
                     group: Literal['main'] | int | None = None, search: str | None = None,
                     with_outcomes: bool = False, thread: int | None = None):
    return await _records(request, True, before, source, status, account, posted_from,
                          posted_before, destination, media, edit_status, media_kind, group, search, with_outcomes, thread)


async def _records(request, queue, before, source, status, account, posted_from,
                   posted_before, destination, media, edit_status, media_kind, group, search, with_outcomes, thread):
    if posted_from and posted_before and posted_from >= posted_before:
        raise HTTPException(422, "posted_from must precede posted_before")
    if any(n is not None and not -(2**63) <= n < 2**63 for n in (before, source, account, destination, thread)):
        raise HTTPException(422, 'Invalid filter ID')
    order = 'd.id' if queue else 'm.id'
    search = (search or '').strip().lower() or None
    if search and len(search) > 100:
        raise HTTPException(422, 'Search must be 100 characters or fewer')
    if isinstance(group, int) and not 0 < group < 2**63:
        raise HTTPException(422, 'Invalid destination')
    scope=await visible_account_ids(request)
    pool = request.app.state.pool
    main_peer = await pool.fetchval("SELECT value FROM app_settings WHERE key='destination'")
    rows = await pool.fetch(f'''SELECT {order} AS id,m.id AS message_id,m.posted_at,m.captured_at,
        s.title,s.id AS source_id,m.telegram_message_id,
        m.captured_by_account_id,a.label AS captured_by_account_label,
        d.id AS delivery_id,d.routing_id,r.label AS destination_label,
        (d.routing_id IS NULL AND d.destination_peer_id::text IS NOT DISTINCT FROM $12::text) AS is_main,d.destination_peer_id,d.destination_thread_id,d.destination_message_id,d.destination_message_ids,d.expected_message_count,d.status,d.delivered_at,d.attempt_count,d.next_attempt_at,
        d.sender_type,d.sender_id,d.edit_count,d.edit_status,d.last_synced_at,d.last_error,m.source_edited_at,m.revision,
        (m.media_reference IS NOT NULL) AS has_media,
        {MEDIA_KIND_SQL} AS media_kind,
        round(extract(epoch FROM m.captured_at-m.posted_at)::numeric,2)::float AS capture_seconds,
        round(extract(epoch FROM d.claimed_at-m.captured_at)::numeric,2)::float AS queue_seconds,
        round(extract(epoch FROM d.delivered_at-d.claimed_at)::numeric,2)::float AS send_seconds,
        extract(epoch FROM d.delivered_at-m.posted_at) AS latency_seconds
        FROM messages m JOIN sources s ON s.id=m.source_id
        LEFT JOIN accounts a ON a.id=m.captured_by_account_id
        JOIN deliveries d ON d.message_id=m.id LEFT JOIN destination_routes r ON r.id=d.routing_id
        WHERE ($1::bigint IS NULL OR {order}<$1)
        AND ($2::bigint IS NULL OR s.id=$2) AND ($3::text IS NULL OR d.status=$3)
        AND ($4::bigint IS NULL OR m.captured_by_account_id=$4)
        AND ($5::timestamptz IS NULL OR m.posted_at >= $5)
        AND ($6::timestamptz IS NULL OR m.posted_at < $6)
        AND ($7::bigint[] IS NULL OR m.captured_by_account_id=ANY($7))
        AND ($8::bigint IS NULL OR d.destination_peer_id=$8)
        AND ($9::boolean IS NULL OR (m.media_reference IS NOT NULL)=$9)
        AND ($10::text IS NULL OR d.edit_status=$10)
        AND ($11::text IS NULL OR ({MEDIA_KIND_SQL})=$11)
        AND (NOT $13::boolean OR (d.routing_id IS NULL AND d.destination_peer_id::text=$12))
        AND ($14::bigint IS NULL OR d.routing_id=$14)
        AND ($15::text IS NULL OR strpos(lower(s.title),$15)>0 OR strpos(lower(r.label),$15)>0
            OR m.telegram_message_id::text=$15 OR m.id::text=$15 OR d.id::text=$15)
        AND ($16::bigint IS NULL OR d.destination_thread_id=$16)
        ORDER BY {order} DESC FETCH FIRST 100 ROWS WITH TIES''',
        before,source,status,account,posted_from,posted_before,scope,destination,media,edit_status,
        media_kind, main_peer, group == 'main', group if isinstance(group,int) else None, search, thread)
    records = [dict(r) for r in rows]
    if with_outcomes and records:
        # Use the recorded targets, never today's source mappings. Even a
        # filtered history entry must show the other groups for that message.
        targets = {r['message_id']: [] for r in records}
        outcomes = await pool.fetch('''SELECT d.message_id,d.id AS delivery_id,d.routing_id,
            r.label AS destination_label, d.destination_peer_id, d.destination_thread_id,
            (d.routing_id IS NULL AND d.destination_peer_id::text IS NOT DISTINCT FROM $2::text) AS is_main,
            d.status,d.attempt_count,d.last_error,d.delivered_at,d.destination_message_id,
            d.destination_message_ids,d.expected_message_count,d.next_attempt_at,
            d.sender_type,d.sender_id,d.edit_count,d.edit_status,d.last_synced_at,
            extract(epoch FROM d.delivered_at-m.posted_at)::float AS latency_seconds,
            extract(epoch FROM d.claimed_at-m.captured_at)::float AS queue_seconds,
            extract(epoch FROM d.delivered_at-d.claimed_at)::float AS send_seconds
            FROM deliveries d JOIN messages m ON m.id=d.message_id
            LEFT JOIN destination_routes r ON r.id=d.routing_id
            WHERE d.message_id=ANY($1::bigint[]) ORDER BY d.id''', list(targets), main_peer)
        for outcome in outcomes:
            targets[outcome['message_id']].append(dict(outcome))
        for record in records:
            # Keep payload linear when a message has many destinations.
            record['outcomes'] = targets.pop(record['message_id'], [])
    return records


@router.get('/record-destinations')
async def record_destinations(request: Request):
    scope = await visible_account_ids(request)
    rows = await request.app.state.pool.fetch('''SELECT r.id,r.label FROM destination_routes r
        WHERE $1::bigint[] IS NULL OR EXISTS (
            SELECT 1 FROM deliveries d JOIN messages m ON m.id=d.message_id
            WHERE d.routing_id=r.id AND m.captured_by_account_id=ANY($1))
        ORDER BY lower(r.label),r.id''', scope)
    return [dict(r) for r in rows]


class HistoryPreview(BaseModel):
    message_ids: list[int] = Field(min_length=1, max_length=100)


@router.post('/history/previews')
async def history_previews(request: Request, body: HistoryPreview):
    # Keep the default lists metadata-only, even for owners.
    require_owner(request)
    if any(not 0 < item < 2**63 for item in body.message_ids):
        raise HTTPException(422, 'Invalid message ID')
    rows = await request.app.state.pool.fetch('''SELECT m.id,left(m.text,120) AS preview
        FROM messages m WHERE m.id=ANY($1::bigint[])
        AND EXISTS(SELECT 1 FROM deliveries d WHERE d.message_id=m.id)''', body.message_ids)
    return [dict(r) for r in rows]


def _captured_text(text, reference):
    # Only extract captions, never the attachment metadata or Telegram entities.
    try:
        snapshot = json.loads(reference or '{}')
    except ValueError:
        return text
    if isinstance(snapshot, dict) and snapshot.get('kind') == 'album':
        members = snapshot.get('members')
        if isinstance(members, list):
            captions = [item['text'] for item in members if isinstance(item, dict)
                        and isinstance(item.get('text'), str) and item['text']]
            if captions:
                return '\n\n'.join(captions)
    return text


@router.get('/deliveries/{item_id}')
async def delivery_detail(item_id: int, request: Request):
    # Raw source content requires an explicit owner request. Do not grant it
    # through account assignments, or disclose whether another record exists.
    require_owner(request)
    pool = request.app.state.pool
    row = await pool.fetchrow('''SELECT d.id,d.message_id,d.status,d.routing_id,d.destination_peer_id,
        d.destination_thread_id,d.destination_message_id,d.destination_message_ids,d.delivered_at,
        d.expected_message_count,d.last_error,m.revision,m.media_reference,
        CASE WHEN m.revision=1 THEN m.text ELSE v.text END AS original_text,
        CASE WHEN m.revision=1 THEN m.media_reference ELSE v.media_reference END AS original_media
        FROM deliveries d JOIN messages m ON m.id=d.message_id
        LEFT JOIN message_revisions v ON v.message_id=m.id AND v.revision=1
        WHERE d.id=$1''', item_id)
    if row is None:
        raise HTTPException(404, 'Delivery not found')
    result = {
        'id': row['id'], 'status': row['status'], 'actions': [],
        'original_text': _captured_text(row['original_text'], row['original_media']),
        'expected_message_count': row['expected_message_count'],
    }
    if row['status'] == 'uncertain':
        result['actions'] = ['reconcile', 'skip']
        if not row['expected_message_count']:
            try:
                snapshot = json.loads(row['media_reference'] or '{}')
                result['expected_message_count'] = len(snapshot['members']) if snapshot.get('kind') == 'album' else 1
            except (ValueError, TypeError, KeyError, AttributeError):
                result['actions'] = ['skip']
        return result
    if row['status'] not in ('failed', 'incomplete'):
        return result
    if row['destination_message_id'] is not None or row['destination_message_ids'] or row['delivered_at']:
        result['blocked'] = 'Known receipts prevent replay.'
        return result
    try:
        await require_replay_eligible(pool, row)
    except HTTPException as exc:
        result['blocked'] = exc.detail
        return result
    retired = row['last_error'] == 'Configuration changed; automatic replay prohibited'
    if retired and (row['status'] != 'failed' or await pool.fetchval(
            "SELECT value FROM app_settings WHERE key='enabled'") == 'true'):
        result['blocked'] = 'Pause forwarding before restoring the original route.'
    elif not await original_route_verified(pool, row):
        result['blocked'] = 'Verify the original destination and bot before replay.'
    else:
        result['actions'] = ['restore-route' if retired else 'retry']
    return result


@router.post('/deliveries/{item_id}/retry')
async def retry_delivery(item_id: int, request: Request):
    require_owner(request)
    async with request.app.state.runtime.lifecycle_lock:
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                row=await conn.fetchrow('SELECT * FROM deliveries WHERE id=$1 FOR UPDATE',item_id)
                if not row or row['status'] not in ('failed','incomplete') or row['last_error']=='Configuration changed; automatic replay prohibited':
                    raise HTTPException(409,'Only failed or incomplete deliveries with unchanged routing can be retried')
                await require_replay_eligible(conn,row)
                if row['destination_message_id'] is not None or row['destination_message_ids'] or row['delivered_at'] is not None:
                    raise HTTPException(409,'Known delivery receipts prohibit replay; reconcile the existing delivery')
                valid=await original_route_verified(conn,row)
                if not valid:
                    raise HTTPException(409,'Configure and verify the original destination before retrying')
                await conn.execute("UPDATE deliveries SET status='pending',attempt_count=0,next_attempt_at=now(),claimed_at=NULL,last_error=NULL WHERE id=$1",item_id)
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',request.state.principal['email'],f'retry_delivery:{item_id}')
    return {'id':item_id}

class RestoreRoute(BaseModel):
    confirm: Literal[True]


@router.post('/deliveries/{item_id}/restore-route')
async def restore_route(item_id: int, body: RestoreRoute, request: Request):
    require_owner(request)
    async with paused_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                row=await conn.fetchrow('SELECT * FROM deliveries WHERE id=$1 FOR UPDATE',item_id)
                if row and row['last_error']=='Fresh start; automatic replay prohibited':
                    raise HTTPException(409,'This delivery was retired by a fresh start; historical replay is prohibited')
                if not row or row['status']!='failed' or row['last_error']!='Configuration changed; automatic replay prohibited':
                    raise HTTPException(409,'Only deliveries retired by a configuration change can be restored')
                await require_replay_eligible(conn,row)
                if row['destination_message_id'] is not None or row['destination_message_ids'] or row['delivered_at'] is not None:
                    raise HTTPException(409,'Known delivery receipts prohibit replay; reconcile the existing delivery')
                valid=await original_route_verified(conn,row)
                if not valid:
                    raise HTTPException(409,'Restore and verify the original destination with the configured delivery bot first')
                await conn.execute("UPDATE deliveries SET status='pending',attempt_count=0,next_attempt_at=now(),claimed_at=NULL,last_error=NULL WHERE id=$1",item_id)
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',request.state.principal['email'],f'delivery_route_restored:{item_id}')
    return {'id':item_id,'status':'pending'}


class SkipUncertain(BaseModel):
    confirm: Literal[True]
    reason: str = Field(min_length=5, max_length=500)


@router.post('/deliveries/{item_id}/skip')
async def skip_uncertain_delivery(item_id: int, body: SkipUncertain, request: Request):
    require_owner(request)
    reason = body.reason.strip()
    if len(reason) < 5:
        raise HTTPException(422, 'Provide a reason of at least 5 non-padding characters')
    # Terminal disposition only: keep source deduplication and all receipts.
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM deliveries WHERE id=$1 AND status='uncertain' FOR UPDATE", item_id)
            if row is None:
                raise HTTPException(409, 'Only uncertain deliveries can be skipped')
            await conn.execute("UPDATE deliveries SET status='skipped',last_error=$2 WHERE id=$1",
                               item_id, 'Skipped by owner; no resend: ' + reason)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",
                request.state.principal['email'], 'skip_uncertain_delivery:' + json.dumps({
                    'delivery_id': item_id, 'reason': reason, 'previous_error': row['last_error'],
                    'receipt_ids': row['destination_message_ids'],
                    'receipt_id': row['destination_message_id']}, ensure_ascii=False))
            await conn.execute("""UPDATE alerts SET resolved_at=now()
                WHERE kind='delivery_uncertain' AND resolved_at IS NULL
                AND details->>'delivery_id'=$1""", str(item_id))
    return {'id': item_id, 'status': 'skipped', 'resent': False}


class Reconcile(BaseModel):
    destination_message_id: int | None = Field(default=None,gt=0)
    destination_message_ids: list[int] | None = Field(default=None,min_length=1,max_length=100)
    reason: str = Field(min_length=5,max_length=500)

@router.post('/deliveries/{item_id}/reconcile')
async def reconcile_delivery(item_id: int, body: Reconcile, request: Request):
    require_owner(request)
    # An explicit owner attestation; never performs a new Telegram send.
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            current = await conn.fetchrow('''SELECT m.media_reference,d.expected_message_count FROM deliveries d
                JOIN messages m ON m.id=d.message_id WHERE d.id=$1 AND d.status='uncertain' FOR UPDATE OF d''',item_id)
            if current is None:
                raise HTTPException(409,'Only uncertain deliveries can be reconciled')
            ids = body.destination_message_ids or ([body.destination_message_id] if body.destination_message_id else [])
            if not ids or any(i<=0 for i in ids) or len(set(ids))!=len(ids):
                raise HTTPException(422,'Provide distinct positive destination message IDs')
            reference = current['media_reference'] or ''
            snapshot = json.loads(reference) if reference.startswith('{') else {}
            expected = current['expected_message_count'] or (len(snapshot['members']) if snapshot.get('kind')=='album' else 1)
            if len(ids)!=expected:
                raise HTTPException(422,f'Provide all {expected} destination message IDs for this delivery')
            row = await conn.fetchrow("""UPDATE deliveries SET status='delivered',destination_message_id=$2,
                destination_message_ids=$3,
                delivered_at=now(),last_error='Manually reconciled by owner'
                WHERE id=$1 AND status='uncertain' RETURNING id""",item_id,ids[0],ids)
            if row is None:
                raise HTTPException(409,'Only uncertain deliveries can be reconciled')
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",f'reconcile_delivery:{item_id}:{ids}:{body.reason}')
    return dict(row)

@router.get('/recovery')
async def recovery(request: Request):
    scope=await visible_account_ids(request)
    rows=await request.app.state.pool.fetch('''SELECT a.label,s.title,s.telegram_peer_id AS source_peer,c.last_message_id,c.updated_at,
        COALESCE(r.error_type,incident.details->>'error_type') AS error_type,
        r.phase AS recorded_phase,r.finished_at AS last_recovery_at,r.recovered_count,
        r.checkpoint_before,r.checkpoint_after
        FROM checkpoints c JOIN accounts a ON a.id=c.account_id JOIN sources s ON s.id=c.source_id
        LEFT JOIN recovery_runs r ON r.account_id=a.id AND r.source_id=s.id
        LEFT JOIN LATERAL (SELECT details FROM alerts WHERE kind='source_recovery_error' AND resolved_at IS NULL
            AND details->>'account'=a.label AND details->>'peer'=s.telegram_peer_id::text ORDER BY created_at DESC LIMIT 1) incident ON true
        WHERE ($1::bigint[] IS NULL OR a.id=ANY($1)) ORDER BY a.label,s.title''',scope)
    import time
    from datetime import datetime,timezone,timedelta
    now=time.monotonic()
    states=request.app.state.runtime.scan_state
    result=[]
    for row in rows:
        item=dict(row)
        state=states.get(row['label'],{}).get(row['source_peer'],{})
        age=max(0,now-state['completed']) if state.get('completed') else None
        item.update(scan_phase=state.get('phase',item.get('recorded_phase') or 'inactive'),
            last_recovery_at=item.get('last_recovery_at') or (datetime.now(timezone.utc)-timedelta(seconds=age) if age is not None else None),
            retry_after_seconds=max(0,round(state.get('retry_at',0)-now)),
            recovered_count=item.get('recovered_count'),progress_known=False)
        result.append(item)
    return result

@router.get('/recovery/events')
async def recovery_events(request:Request,before:int|None=None):
    scope=await visible_account_ids(request)
    return [dict(row) for row in await request.app.state.pool.fetch('''SELECT e.id,a.label,s.title,e.phase,
        e.started_at,e.finished_at,e.checkpoint_before,e.checkpoint_after,e.recovered_count,e.error_type
        FROM recovery_events e JOIN accounts a ON a.id=e.account_id JOIN sources s ON s.id=e.source_id
        WHERE ($1::bigint[] IS NULL OR e.account_id=ANY($1)) AND ($2::bigint IS NULL OR e.id<$2)
        ORDER BY e.id DESC LIMIT 100''',scope,before)]

@router.post('/recovery/{label}')
async def request_recovery(label: str, request: Request):
    account_id=await request.app.state.pool.fetchval('SELECT id FROM accounts WHERE label=$1 AND archived_at IS NULL',label)
    if account_id is None:
        raise HTTPException(404,'Account not found')
    await require_account(request,account_id)
    if not request.app.state.runtime.request_recovery(label):
        raise HTTPException(409,'Account is not active')
    return {'requested':True}

@router.get('/audit')
async def audit(request: Request):
    require_owner(request)
    return [dict(r) for r in await request.app.state.pool.fetch('SELECT * FROM audit_events ORDER BY id DESC LIMIT 100')]

@router.get('/alerts')
async def alerts(request: Request):
    require_owner(request)
    return await recent_alerts(request.app.state.pool)


async def recent_alerts(db):
    from signalflex.notifications import TITLES
    # Limit before joining. Legacy and pruned deliveries still have useful alerts.
    rows = [dict(r) for r in await db.fetch('''
        SELECT a.*, s.title AS source_title
        FROM (SELECT * FROM alerts ORDER BY id DESC LIMIT 100) a
        LEFT JOIN deliveries d ON d.id = CASE
            WHEN a.details->>'delivery_id' ~ '^[0-9]{1,18}$'
            THEN (a.details->>'delivery_id')::bigint END
        LEFT JOIN messages m ON m.id=d.message_id
        LEFT JOIN sources s ON s.id=m.source_id
        ORDER BY a.id DESC
    ''')]
    for row in rows:
        row['title'] = TITLES.get(row['kind'])
    return rows

@router.get('/alerts/channels')
async def alert_channels(request: Request):
    """Whether each alert channel is set up and actually delivering."""
    require_owner(request)
    from signalflex.settings import operational_settings
    from signalflex.notifications import HEARTBEAT_STATE, enabled_channels
    pool = request.app.state.pool
    config = await operational_settings(pool)
    active = set(enabled_channels(config))
    stats = {r['channel']: dict(r) for r in await pool.fetch('''SELECT channel,
        max(sent_at) FILTER (WHERE last_error IS NULL) AS last_sent_at,
        count(*) FILTER (WHERE sent_at IS NULL) AS pending,
        count(*) FILTER (WHERE sent_at IS NULL AND attempt_count>0) AS failing,
        (array_agg(last_error ORDER BY next_attempt_at DESC) FILTER (WHERE sent_at IS NULL AND last_error IS NOT NULL))[1] AS last_error
        FROM alert_notifications GROUP BY channel''')}
    result = {}
    for name in ('telegram', 'email'):
        row = stats.get(name, {})
        result[name] = {'enabled': name in active, 'configured': bool(config[name].get('enabled')),
            'last_sent_at': row['last_sent_at'].isoformat() if row.get('last_sent_at') else None,
            'pending': row.get('pending', 0), 'failing': row.get('failing', 0), 'last_error': row.get('last_error')}
    result['heartbeat'] = {'enabled': bool(config['heartbeat'].get('enabled') and config['heartbeat'].get('url')), **HEARTBEAT_STATE}
    result['open'] = await pool.fetchval('SELECT count(*) FROM alerts WHERE resolved_at IS NULL')
    return result

@router.post('/alerts/resolve-all')
async def resolve_all_alerts(request: Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            count = await conn.fetchval('WITH x AS (UPDATE alerts SET resolved_at=now() WHERE resolved_at IS NULL RETURNING 1) SELECT count(*) FROM x')
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','alerts_resolved_all')")
    return {'resolved': count}

@router.post('/alerts/{item_id}/resolve')
async def resolve_alert(item_id: int, request: Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                'UPDATE alerts SET resolved_at=now() WHERE id=$1 RETURNING id', item_id)
            if row is None:
                raise HTTPException(404, 'Not found')
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)","alert_resolved")
            return dict(row)


@router.get('/settings')
async def settings(request: Request):
    require_owner(request)
    import os
    from signalflex.secrets import configuration
    api, destination, enabled = await configuration(request.app.state.pool)
    thread = await request.app.state.pool.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
    return {'runtime':request.app.state.runtime.status,
        'auth_mode':os.environ.get('AUTH_MODE', 'cloudflare'),
        'destination_configured':bool(destination), 'destination':str(destination) if destination else None,
        'destination_thread_id':int(thread) if thread is not None else None,
        'api_configured':bool(api), 'telegram_enabled':enabled}

class Account(BaseModel):
    label: str = Field(min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_-]+$')

class Source(BaseModel):
    account_id: int = Field(gt=0)
    title: str = Field(min_length=1,max_length=200)
    peer_id: str = Field(pattern=r'^-[1-9][0-9]{0,17}$')

class Enabled(BaseModel):
    enabled: bool

@router.get('/accounts')
async def accounts(request: Request):
    scope=await visible_account_ids(request)
    rows = await request.app.state.pool.fetch('SELECT a.id,a.label,a.enabled,a.owner_user_id,(s.account_id IS NOT NULL) AS authorized FROM accounts a LEFT JOIN account_sessions s ON s.account_id=a.id WHERE a.archived_at IS NULL AND ($1::bigint[] IS NULL OR a.id=ANY($1)) ORDER BY a.id',scope)
    states=request.app.state.runtime.health()['accounts']
    result=[]
    for row in rows:
        item=dict(row)
        item['can_authorize']=item['owner_user_id']==request.state.principal['id']
        state=states.get(item['label'],{})
        item['connection_status']=('disabled' if not item['enabled'] else 'authorization_required' if not item['authorized'] else 'connected' if state.get('connected') else 'waiting')
        item['last_scan_age_seconds']=state.get('last_scan_age_seconds')
        result.append(item)
    return result

@router.post('/accounts', status_code=201)
async def add_account(body: Account, request: Request):
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            try:
                row = await conn.fetchrow(
                    'INSERT INTO accounts(label,session_secret_ref,enabled,owner_user_id) VALUES($1,$2,false,$3) ON CONFLICT(label) DO UPDATE SET archived_at=NULL WHERE accounts.archived_at IS NOT NULL AND accounts.owner_user_id=$3 RETURNING id,label,enabled',
                    body.label, 'TELEGRAM_SESSION_'+body.label.upper(),request.state.principal['id'])
            except asyncpg.UniqueViolationError:
                raise HTTPException(409,'Account label already exists')
            if row is None:
                raise HTTPException(409,"Account label already exists")
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)","account_created")
            return dict(row)


@router.get('/sources')
async def sources(request: Request):
    scope=await visible_account_ids(request)
    rows = await request.app.state.pool.fetch('''SELECT s.id,s.title,s.telegram_peer_id::text AS peer_id,s.enabled,s.copying_restricted,
        (SELECT count(*) FROM messages m WHERE m.source_id=s.id AND ($1::bigint[] IS NULL OR m.captured_by_account_id=ANY($1))) AS received_messages,
        (SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE m.source_id=s.id AND d.status='delivered' AND ($1::bigint[] IS NULL OR m.captured_by_account_id=ANY($1))) AS delivered_messages,
        (SELECT max(updated_at) FROM checkpoints c WHERE c.source_id=s.id AND ($1::bigint[] IS NULL OR c.account_id=ANY($1))) AS last_sync
        FROM sources s WHERE s.archived_at IS NULL AND ($1::bigint[] IS NULL OR EXISTS(SELECT 1 FROM account_sources x WHERE x.source_id=s.id AND x.account_id=ANY($1))) ORDER BY s.sort_order,s.id''',scope)
    return [dict(r) for r in rows]


class SourceOrder(BaseModel):
    ids: list[int] = Field(max_length=1000)


@router.put('/sources/order')
async def order_sources(body: SourceOrder, request: Request):
    """Owner only: save the drag-and-drop order of the source list (first = highest priority)."""
    if await visible_account_ids(request) is not None:
        raise HTTPException(403, 'Only the owner can change the source order')
    await request.app.state.pool.execute('''UPDATE sources s SET sort_order=o.rank FROM unnest($1::bigint[]) WITH ORDINALITY AS o(id,rank)
        WHERE s.id=o.id''', body.ids)
    await request.app.state.pool.execute("INSERT INTO audit_events(actor,action) VALUES('owner','sources_reordered')")
    return {'ok': True}

@router.post('/sources', status_code=201)
async def add_source(body: Source, request: Request):
    await require_account(request,body.account_id)
    async with live_configuration(request):
        target=await validate_source(request,body.account_id,int(body.peer_id),metadata_only=True)
        restricted=bool(getattr(getattr(target,'entity',None),'noforwards',False))
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                destination=await conn.fetchval("SELECT value FROM app_settings WHERE key='destination'")
                if body.peer_id==destination:
                    raise HTTPException(409,'Destination cannot also be a source')
                row=await conn.fetchrow('''INSERT INTO sources(title,telegram_peer_id,enabled,copying_restricted) VALUES($1,$2,false,$3)
                    ON CONFLICT(telegram_peer_id) DO UPDATE SET archived_at=NULL,
                    copying_restricted=EXCLUDED.copying_restricted,
                    enabled=CASE WHEN EXCLUDED.copying_restricted THEN false ELSE sources.enabled END
                    RETURNING id,title,telegram_peer_id::text AS peer_id,enabled,copying_restricted''',body.title,int(body.peer_id),restricted)
                # One collector per source: an existing collector is kept.
                await conn.execute('INSERT INTO account_sources(account_id,source_id) SELECT $1,$2 WHERE NOT EXISTS(SELECT 1 FROM account_sources WHERE source_id=$2)',body.account_id,row['id'])
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f"source_added:{row['id']}")
                return dict(row)


class AccountUpdate(BaseModel):
    label: str | None = Field(default=None,min_length=1,max_length=80,pattern=r'^[a-zA-Z0-9_-]+$')
    enabled: bool | None = None

class SourceUpdate(BaseModel):
    title: str | None = Field(default=None,min_length=1,max_length=200)
    enabled: bool | None = None

async def update_configuration(request,table,item_id,body):
    if table=='accounts':
        await require_account(request,item_id)
    else:
        await require_source(request,item_id,mutate=True)
    async with live_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                if table=='sources' and body.enabled is True:
                    restricted=await conn.fetchval('SELECT copying_restricted FROM sources WHERE id=$1 FOR UPDATE',item_id)
                    if restricted:
                        raise HTTPException(409,'Metadata only: copying-restricted sources cannot be enabled')
                field='label' if table=='accounts' else 'title'
                name=getattr(body,field)
                try:
                    row=await conn.fetchrow(f'UPDATE {table} SET {field}=COALESCE($2,{field}),enabled=COALESCE($3,enabled) WHERE id=$1 AND archived_at IS NULL RETURNING id,{field},enabled',item_id,name,body.enabled)
                except asyncpg.UniqueViolationError:
                    raise HTTPException(409,'Name already exists')
                if row is None:
                    raise HTTPException(404,'Not found')
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",f'{table}_updated:{item_id}')
                return dict(row)

@router.patch('/accounts/{item_id}')
async def toggle_account(item_id:int,body:AccountUpdate,request:Request):
    return await update_configuration(request,'accounts',item_id,body)

@router.patch('/sources/{item_id}')
async def toggle_source(item_id:int,body:SourceUpdate,request:Request):
    return await update_configuration(request,'sources',item_id,body)

async def archive_configuration(request,table,item_id):
    if table=='accounts':
        await require_account_owner(request,item_id)
    else:
        await require_source(request,item_id,mutate=True)
    async with live_configuration(request):
        async with request.app.state.onboarding.lock:
            if table=='accounts':
                request.app.state.onboarding.last_start.pop(item_id,None)
                item=request.app.state.onboarding.pending.pop(item_id,None)
                if item:
                    await item['client'].disconnect()
            async with request.app.state.pool.acquire() as conn:
                async with conn.transaction():
                    row=await conn.fetchrow(f'UPDATE {table} SET enabled=false,archived_at=now() WHERE id=$1 AND archived_at IS NULL RETURNING id',item_id)
                    if row is None:
                        raise HTTPException(404,'Not found')
                    if table=='accounts':
                        await conn.execute('DELETE FROM account_sessions WHERE account_id=$1',item_id)
                        await conn.execute('DELETE FROM account_assignments WHERE account_id=$1',item_id)
                        await conn.execute("DELETE FROM app_settings WHERE key IN ('destination','delivery_account') AND EXISTS(SELECT 1 FROM app_settings WHERE key='delivery_account' AND value=$1)",str(item_id))
                    column='account_id' if table=='accounts' else 'source_id'
                    await conn.execute(f'DELETE FROM account_sources WHERE {column}=$1',item_id)
                    await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",f'{table}_archived:{item_id}')
    return {'archived':True}

@router.delete('/accounts/{item_id}')
async def archive_account(item_id:int,request:Request):
    return await archive_configuration(request,'accounts',item_id)

@router.delete('/sources/{item_id}')
async def archive_source(item_id:int,request:Request):
    return await archive_configuration(request,'sources',item_id)

@router.get('/mappings')
async def mappings(request: Request):
    scope=await visible_account_ids(request)
    return [dict(r) for r in await request.app.state.pool.fetch('SELECT account_id,source_id FROM account_sources WHERE ($1::bigint[] IS NULL OR account_id=ANY($1)) ORDER BY account_id,source_id',scope)]

@router.put('/accounts/{account_id}/sources/{source_id}')
async def assign(account_id: int, source_id: int, request: Request, replace: bool = False):
    """Make account_id the single collector for source_id.

    A source is collected by exactly one account. Without replace=true an existing
    collector is kept and a conflict is reported; with replace=true the previous
    collector mapping is removed in the same transaction.
    """
    await require_account(request,account_id)
    async with live_configuration(request):
        peer=await request.app.state.pool.fetchval('SELECT telegram_peer_id FROM sources WHERE id=$1 AND archived_at IS NULL',source_id)
        if peer is None:
            raise HTTPException(404,'Source not found')
        current=await request.app.state.pool.fetch('SELECT x.account_id,a.label FROM account_sources x JOIN accounts a ON a.id=x.account_id WHERE x.source_id=$1 AND x.account_id<>$2 ORDER BY x.account_id',source_id,account_id)
        if current and not replace:
            raise HTTPException(409,f"Already collected by {current[0]['label']}. Change the collector in Source channels.")
        if current:
            await require_source(request,source_id,mutate=True)
        target=await validate_source(request,account_id,peer,metadata_only=True)
        restricted=bool(getattr(getattr(target,'entity',None),'noforwards',False))
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                destination=await conn.fetchval("SELECT value FROM app_settings WHERE key='destination'")
                if str(peer)==destination:
                    raise HTTPException(409,'Destination cannot also be a source')
                # Telegram is the source of truth: restriction may be added or lifted by the channel owner.
                await conn.execute('UPDATE sources SET copying_restricted=$2,enabled=enabled AND NOT $2 WHERE id=$1',source_id,restricted)
                await conn.execute('DELETE FROM account_sources WHERE source_id=$1 AND account_id<>$2',source_id,account_id)
                await conn.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2) ON CONFLICT DO NOTHING',account_id,source_id)
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'mapping_assigned:{account_id}:{source_id}')
    return {'assigned':True,'account_id':account_id}


@router.post('/sources/{source_id}/recheck')
async def recheck_source(source_id: int, request: Request):
    """Re-read the channel's copy restriction through a visible mapped account."""
    scope=await visible_account_ids(request)
    async with live_configuration(request):
        row=await request.app.state.pool.fetchrow('''SELECT s.telegram_peer_id,(SELECT x.account_id FROM account_sources x
            JOIN accounts a ON a.id=x.account_id AND a.archived_at IS NULL JOIN account_sessions sess ON sess.account_id=a.id
            WHERE x.source_id=s.id AND ($2::bigint[] IS NULL OR x.account_id=ANY($2)) ORDER BY x.account_id LIMIT 1) AS account_id
            FROM sources s WHERE s.id=$1 AND s.archived_at IS NULL''',source_id,scope)
        if row is None:
            raise HTTPException(404,'Source not found')
        if row['account_id'] is None:
            raise HTTPException(409,'Map this source to a connected account first')
        target=await validate_source(request,row['account_id'],row['telegram_peer_id'],metadata_only=True)
        restricted=bool(getattr(getattr(target,'entity',None),'noforwards',False))
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                result=await conn.fetchrow('''UPDATE sources SET copying_restricted=$2,enabled=enabled AND NOT $2 WHERE id=$1
                    RETURNING id,title,telegram_peer_id::text AS peer_id,enabled,copying_restricted''',source_id,restricted)
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'source_rechecked:{source_id}')
    return dict(result)


@router.delete('/accounts/{account_id}/sources/{source_id}')
async def unassign(account_id:int,source_id:int,request:Request):
    await require_account(request,account_id)
    async with live_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('DELETE FROM account_sources WHERE account_id=$1 AND source_id=$2',account_id,source_id)
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'mapping_unassigned:{account_id}:{source_id}')
    return {'assigned':False}


# --- Archive: archived accounts and sources, restore, and confirmed permanent delete (owner only) ---

class Purge(BaseModel):
    confirm: Literal[True]

@router.get('/archive')
async def archive(request: Request):
    require_owner(request)
    pool=request.app.state.pool
    accounts=await pool.fetch('''SELECT a.id,a.label,a.archived_at,u.email AS owner_email,
        (SELECT count(*) FROM messages m WHERE m.captured_by_account_id=a.id) AS captured_messages
        FROM accounts a LEFT JOIN team_users u ON u.id=a.owner_user_id
        WHERE a.archived_at IS NOT NULL ORDER BY a.archived_at DESC,a.id''')
    sources=await pool.fetch('''SELECT s.id,s.title,s.telegram_peer_id::text AS peer_id,s.archived_at,s.copying_restricted,
        (SELECT count(*) FROM messages m WHERE m.source_id=s.id) AS stored_messages
        FROM sources s WHERE s.archived_at IS NOT NULL ORDER BY s.archived_at DESC,s.id''')
    return {'accounts':[dict(r) for r in accounts],'sources':[dict(r) for r in sources]}

@router.post('/archive/{table}/{item_id}/restore')
async def restore_archived(table: Literal['accounts','sources'], item_id: int, request: Request):
    require_owner(request)
    async with live_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                # Restored items return paused: accounts need a fresh login, sources need a collector.
                row=await conn.fetchrow(f'UPDATE {table} SET archived_at=NULL,enabled=false WHERE id=$1 AND archived_at IS NOT NULL RETURNING id',item_id)
                if row is None:
                    raise HTTPException(404,'Archived item not found')
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',request.state.principal['email'],f'{table}_restored:{item_id}')
    return {'restored':True,'id':item_id}

@router.post('/archive/accounts/{item_id}/purge')
async def purge_account(item_id: int, body: Purge, request: Request):
    require_owner(request)
    async with live_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                row=await conn.fetchrow('SELECT id,label FROM accounts WHERE id=$1 AND archived_at IS NOT NULL FOR UPDATE',item_id)
                if row is None:
                    raise HTTPException(404,'Archived account not found')
                # Archiving already removed the login; a live Telegram session is never deleted here.
                if await conn.fetchval('SELECT 1 FROM account_sessions WHERE account_id=$1',item_id):
                    raise HTTPException(409,'This account still has a Telegram session and cannot be permanently deleted')
                if await conn.fetchval("SELECT 1 FROM app_settings WHERE key='delivery_account' AND value=$1",str(item_id)):
                    raise HTTPException(409,'This account is still referenced as the delivery account')
                for sql in ('DELETE FROM recovery_events WHERE account_id=$1','DELETE FROM recovery_runs WHERE account_id=$1',
                            'DELETE FROM checkpoints WHERE account_id=$1','DELETE FROM account_sources WHERE account_id=$1',
                            'DELETE FROM account_assignments WHERE account_id=$1','DELETE FROM accounts WHERE id=$1'):
                    await conn.execute(sql,item_id)
                # Captured messages are kept; their provenance becomes unknown (ON DELETE SET NULL).
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',request.state.principal['email'],f"accounts_purged:{item_id}:{row['label']}")
    return {'deleted':True,'id':item_id}

class SourcePurge(Purge):
    remove_test_reports: StrictBool = False
    typed_name: str | None = None
    preview: dict[str, StrictInt] | None = None


# The metric views count each receipt exactly once, including earlier cleanup.
# Job IDs are the only link to calls. Never infer a source from labels or dates.
_PURGE_COUNTS = '''
    WITH m AS (SELECT id FROM metric_messages WHERE source_id=$1),
         j AS (SELECT id FROM metric_ai_jobs WHERE source_id=$1)
    SELECT s.id AS source_id,
        (SELECT count(*) FROM m) AS messages,
        (SELECT count(*) FROM metric_deliveries WHERE message_id IN (SELECT id FROM m)) AS deliveries,
        (SELECT count(*) FROM metric_edit_jobs WHERE message_id IN (SELECT id FROM m)) AS edits,
        (SELECT count(*) FROM j) AS ai_jobs,
        (SELECT count(*) FROM metric_ai_calls WHERE job_id IN (SELECT id FROM j)) AS ai_calls,
        (SELECT count(*) FROM signal_ledger WHERE source_id=$1) AS ledger
    FROM sources s WHERE s.id=$1 AND s.archived_at IS NOT NULL'''


@router.get('/archive/sources/{item_id}/purge-preview')
async def source_purge_preview(item_id: int, request: Request):
    require_owner(request)
    counts = await request.app.state.pool.fetchrow(_PURGE_COUNTS, item_id)
    if not counts:
        raise HTTPException(404, 'Archived source not found')
    return dict(counts)


async def remove_test_activity(conn, row, body):
    from signalflex.signal_ledger import LOCK

    sid = row['id']
    if body.typed_name != (row['title'].strip() or str(row['telegram_peer_id'])):
        raise HTTPException(422, 'Type the archived source name to confirm.')
    # Serialize with receipt backfill and prevent workers claiming pending rows.
    await conn.execute('SELECT pg_advisory_xact_lock($1::bigint)', LOCK)
    await conn.execute('SELECT id FROM ai_jobs WHERE source_id=$1 FOR UPDATE', sid)
    if await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM ai_jobs WHERE source_id=$1
            AND (status IN ('processing','sending') OR original_status='sending'))''', sid):
        raise HTTPException(409, 'AI work is in progress. Try again when it finishes.')
    counts = dict(await conn.fetchrow(_PURGE_COUNTS, sid))
    if counts != body.preview:
        raise HTTPException(409, 'Counts changed. Close and reopen this dialog to review them.')
    # The ledger self-reference uses ON DELETE SET NULL.
    deleted = await conn.execute('DELETE FROM signal_ledger WHERE source_id=$1', sid)
    if deleted != f"DELETE {counts['ledger']}":
        raise HTTPException(409, 'Ledger changed. Reopen the dialog and try again.')
    await conn.execute('''DELETE FROM ai_calls WHERE job_id IN
        (SELECT id FROM metric_ai_jobs WHERE source_id=$1)''', sid)
    await conn.execute('DELETE FROM ai_jobs WHERE source_id=$1', sid)
    await conn.execute('DELETE FROM pilotx_export_identities WHERE source_id=$1', sid)
    return counts


async def remove_test_metrics(conn, counts):
    # Run last, after every BEFORE DELETE archive trigger, in the same transaction.
    # Never disable shared triggers. Keep parent IDs until their children are gone.
    for key, predicate in (
        ('ai_calls', 'job_id IN (SELECT id FROM stats_ai_jobs WHERE source_id=$1)'),
        ('ai_jobs', 'source_id=$1'),
        ('edits', 'message_id IN (SELECT id FROM stats_messages WHERE source_id=$1)'),
        ('deliveries', 'message_id IN (SELECT id FROM stats_messages WHERE source_id=$1)'),
        ('messages', 'source_id=$1'),
    ):
        table = 'edit_jobs' if key == 'edits' else key
        result = await conn.execute(f'DELETE FROM stats_{table} WHERE {predicate}', counts['source_id'])
        if result != f'DELETE {counts[key]}':
            raise HTTPException(409, 'Report counts changed. Reopen the dialog and try again.')


@router.post('/archive/sources/{item_id}/purge')
async def purge_source(item_id: int, body: SourcePurge, request: Request):
    require_owner(request)
    async with live_configuration(request):
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                row=await conn.fetchrow('SELECT id,title,telegram_peer_id FROM sources WHERE id=$1 AND archived_at IS NOT NULL FOR UPDATE',item_id)
                if row is None:
                    raise HTTPException(404,'Archived source not found')
                messages='SELECT id FROM messages WHERE source_id=$1'
                counts = None
                if body.remove_test_reports:
                    counts = await remove_test_activity(conn, row, body)
                    await conn.execute(f'SELECT id FROM deliveries WHERE message_id IN ({messages}) FOR UPDATE', item_id)
                    await conn.execute(f'SELECT id FROM edit_jobs WHERE message_id IN ({messages}) FOR UPDATE', item_id)
                busy=await conn.fetchval(f'''SELECT EXISTS(SELECT 1 FROM deliveries WHERE message_id IN ({messages}) AND status='sending')
                    OR EXISTS(SELECT 1 FROM edit_jobs WHERE message_id IN ({messages}) AND status='sending')''',item_id)
                if busy:
                    raise HTTPException(409,'Some of this source’s messages are being sent right now. Try again in a minute.')
                for sql in (f'DELETE FROM edit_jobs WHERE message_id IN ({messages}) OR delivery_id IN (SELECT id FROM deliveries WHERE message_id IN ({messages}))',
                            f'DELETE FROM message_revisions WHERE message_id IN ({messages})',
                            f'DELETE FROM deliveries WHERE message_id IN ({messages})',
                            'DELETE FROM messages WHERE source_id=$1','DELETE FROM recovery_events WHERE source_id=$1',
                            'DELETE FROM recovery_runs WHERE source_id=$1','DELETE FROM checkpoints WHERE source_id=$1',
                            'DELETE FROM account_sources WHERE source_id=$1','DELETE FROM sources WHERE id=$1'):
                    await conn.execute(sql,item_id)
                if counts:
                    await remove_test_metrics(conn, counts)
                    action = 'test_source_purged:' + json.dumps(counts, sort_keys=True)
                else:
                    action = f"sources_purged:{item_id}:{row['title'][:80]}"
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)', request.state.principal['email'], action)
    return {'deleted':True,'id':item_id}
