"""Owner-managed private destinations, verified with the existing sending bot."""
import json
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from telethon import types
from signalflex.auth import owner_authorize, require_owner
from signalflex.delivery_bot import delivery_bot_configuration, metadata, verify_destination
from signalflex.media_policy import MediaKind
from signalflex.onboarding import account_client, topic_request

router = APIRouter(dependencies=[Depends(owner_authorize)])


class RouteInput(BaseModel):
    account_id: int = Field(gt=0)
    expected_updated_at: datetime | None = None
    create_only: bool = False
    preserve_discovery_account: bool = False
    peer_id: int = Field(lt=0)
    thread_id: int | None = Field(default=None, gt=0)
    label: str = Field(min_length=1, max_length=100)
    enabled: bool = False
    all_sources: bool = False
    full_content: bool = True
    source_ids: list[int] = Field(default_factory=list, max_length=1000)

    @field_validator('label')
    @classmethod
    def clean_label(cls, value):
        value = value.strip()
        if not value or any(ord(c) < 32 for c in value):
            raise ValueError('Invalid label')
        return value

    @field_validator('source_ids')
    @classmethod
    def clean_sources(cls, value):
        if any(i <= 0 for i in value) or len(value) != len(set(value)):
            raise ValueError('Invalid source selection')
        return sorted(value)


class MediaPolicyInput(BaseModel):
    model_config = {'extra': 'forbid', 'strict': True}

    source_id: int = Field(gt=0, le=2**63 - 1)
    route_id: int | None = Field(gt=0, le=2**63 - 1)
    allowed: list[MediaKind] | None = Field(max_length=9)

    @field_validator('allowed')
    @classmethod
    def unique_kinds(cls, value):
        if value is None:
            return None
        if len(value) != len(set(value)):
            raise ValueError('Choose each content type only once')
        return sorted(value)


async def require_drained(conn, route_id):
    busy = await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM deliveries WHERE routing_id=$1 AND status IN ('pending','sending'))
        OR EXISTS(SELECT 1 FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id
            WHERE d.routing_id=$1 AND e.status IN ('pending','sending'))""", route_id)
    if busy:
        raise HTTPException(409, 'Wait for this secondary destination queue to finish before changing its mapping')


@router.get('/routing')
async def state(request: Request):
    require_owner(request)
    pool = request.app.state.pool
    # Deleted extra groups retain receipts with a null route ID. Always
    # match peer and topic as well, and include both kinds of AI delivery.
    main = await pool.fetchrow("""WITH target AS (
            SELECT value::bigint AS peer,
                (SELECT value::bigint FROM app_settings WHERE key='destination_thread_id') AS topic,
                (SELECT value::jsonb FROM app_settings WHERE key='destination_display') AS display
            FROM app_settings WHERE key='destination')
        SELECT peer,topic,CASE WHEN display->>'peer'=peer::text THEN display->>'title' END AS title,
            greatest(
                (SELECT max(delivered_at) FROM deliveries WHERE status='delivered' AND routing_id IS NULL
                 AND destination_peer_id=peer AND destination_thread_id IS NOT DISTINCT FROM topic),
                (SELECT max(delivered_at) FROM ai_jobs WHERE status='delivered'
                 AND destination_peer_id=peer AND destination_thread_id IS NOT DISTINCT FROM topic),
                (SELECT max(original_delivered_at) FROM ai_jobs WHERE original_status='delivered'
                 AND original_peer_id=peer AND original_thread_id IS NOT DISTINCT FROM topic)
            ) AS last_delivery FROM target""")
    return {'primary_unchanged': True, 'main': dict(main) if main else None,
        'bot': metadata(await delivery_bot_configuration(pool)),
        'media_policies': [dict(r) for r in await pool.fetch("""SELECT p.source_id,p.route_id,p.allowed
            FROM direct_media_policies p JOIN sources s ON s.id=p.source_id
            WHERE s.archived_at IS NULL AND NOT s.copying_restricted
            ORDER BY p.source_id,p.route_id NULLS FIRST""")],
        'routes': [dict(r) for r in await pool.fetch("""SELECT r.*,max(d.delivered_at) AS last_delivery
            FROM destination_routes r LEFT JOIN deliveries d ON d.routing_id=r.id AND d.status='delivered'
                AND d.destination_peer_id=r.peer_id AND d.destination_thread_id IS NOT DISTINCT FROM r.thread_id
            GROUP BY r.id ORDER BY r.id""")],
        'sources': [dict(r) for r in await pool.fetch('''SELECT id,title,telegram_peer_id,enabled,ai_analysis,copying_restricted
            FROM sources WHERE archived_at IS NULL ORDER BY title''')],
        'accounts': [dict(r) for r in await pool.fetch('''SELECT id,label FROM accounts
            WHERE archived_at IS NULL AND session_secret_ref IS NOT NULL ORDER BY label''')]}


async def check_media_mapping(conn, source_id, route_id):
    source = await conn.fetchrow("""SELECT copying_restricted FROM sources
        WHERE id=$1 AND archived_at IS NULL FOR SHARE""", source_id)
    if source is None:
        raise HTTPException(404, 'Source not found')
    if source['copying_restricted']:
        raise HTTPException(422, 'Media filters apply to direct sources only')
    if route_id is None:
        if not await conn.fetchval("SELECT value FROM app_settings WHERE key='destination' FOR SHARE"):
            raise HTTPException(409, 'Configure the main destination first')
    elif not await conn.fetchval("""SELECT id FROM destination_routes
            WHERE id=$1 AND (all_sources OR $2::bigint=ANY(source_ids)) FOR SHARE""", route_id, source_id):
        raise HTTPException(409, 'The source is not mapped to this destination. Refresh and try again.')

    # Lock queued work until commit. A worker that already started must finish
    # before the UI can promise the new filter is active.
    jobs = await conn.fetch("""SELECT d.status FROM deliveries d JOIN messages m ON m.id=d.message_id
        WHERE m.source_id=$1 AND d.routing_id IS NOT DISTINCT FROM $2::bigint
        AND d.status IN ('pending','sending') FOR UPDATE OF d""", source_id, route_id)
    edits = await conn.fetch("""SELECT e.status FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id
        JOIN messages m ON m.id=d.message_id WHERE m.source_id=$1
        AND d.routing_id IS NOT DISTINCT FROM $2::bigint AND e.status IN ('pending','sending')
        FOR UPDATE OF e""", source_id, route_id)
    if any(row['status'] == 'sending' for row in jobs + edits):
        raise HTTPException(409, 'A send is in progress. Wait for delivery to finish and try again.')


@router.put('/routing/media-policy')
async def save_media_policy(body: MediaPolicyInput, request: Request):
    """Set a per-source allowlist or restore the existing route default with null."""
    require_owner(request)
    async with request.app.state.runtime.lifecycle_lock:
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(736294102)')
                await check_media_mapping(conn, body.source_id, body.route_id)
                if body.allowed is None:
                    await conn.execute("""DELETE FROM direct_media_policies
                        WHERE source_id=$1 AND route_id IS NOT DISTINCT FROM $2::bigint""",
                        body.source_id, body.route_id)
                else:
                    await conn.execute("""INSERT INTO direct_media_policies(source_id,route_id,allowed)
                        VALUES($1,$2,$3) ON CONFLICT(source_id,route_id)
                        DO UPDATE SET allowed=EXCLUDED.allowed""", body.source_id, body.route_id, body.allowed)
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',
                    request.state.principal['email'], 'direct_media_policy_saved:' + body.model_dump_json())
    return body.model_dump()


async def verify_selection(pool, body):
    if await pool.fetchval('SELECT EXISTS(SELECT 1 FROM sources WHERE telegram_peer_id=$1 AND archived_at IS NULL)', body.peer_id):
        raise HTTPException(409, 'A source cannot also be a destination')
    count = await pool.fetchval('SELECT count(*) FROM sources WHERE id=ANY($1::bigint[]) AND archived_at IS NULL', body.source_ids)
    if count != len(body.source_ids):
        raise HTTPException(422, 'A selected source is no longer available')
    if await pool.fetchval("SELECT value FROM app_settings WHERE key='destination'") == str(body.peer_id):
        raise HTTPException(409, 'The main destination is unchanged; choose a different group')
    if await pool.fetchval('SELECT EXISTS(SELECT 1 FROM sources WHERE id=ANY($1::bigint[]) AND copying_restricted)', body.source_ids):
        raise HTTPException(422, 'Choose direct-forwarding sources; secondary delivery does not use the AI route')
    if body.enabled and not body.all_sources and not body.source_ids:
        raise HTTPException(422, 'Choose all sources or at least one source before enabling this destination')
    closed = False
    async with account_client(pool, body.account_id) as client:
        target = next((d for d in await client.get_dialogs() if d.id == body.peer_id and d.is_group
            and isinstance(d.entity, (types.Chat, types.Channel))), None)
        if target is None:
            raise HTTPException(422, 'Choose a group joined by the selected account')
        if body.thread_id is not None:
            if not getattr(target.entity, 'forum', False):
                raise HTTPException(422, 'This group has no topics')
            result = await client(topic_request('GetForumTopicsByIDRequest', target.entity, topics=[body.thread_id]))
            topic = next((t for t in result.topics if isinstance(t, types.ForumTopic) and t.id == body.thread_id), None)
            if not topic:
                raise HTTPException(422, 'Selected topic is unavailable')
            closed = bool(getattr(topic, 'closed', False))
    bot = await delivery_bot_configuration(pool)
    await verify_destination(bot, body.peer_id, body.thread_id, closed=closed)
    return bot


@router.put('/routing/destinations')
async def save(body: RouteInput, request: Request):
    require_owner(request)
    pool = request.app.state.pool
    async with request.app.state.runtime.lifecycle_lock:
        bot = await verify_selection(pool, body)
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(736294102)")
                existing = await conn.fetchrow('SELECT * FROM destination_routes WHERE peer_id=$1', body.peer_id)
                if existing and body.create_only:
                    raise HTTPException(409, 'This group already exists. Edit its saved destination instead.')
                if body.expected_updated_at is not None and (not existing or existing['updated_at'] != body.expected_updated_at):
                    raise HTTPException(409, 'This destination changed. Refresh and reopen it before saving.')
                if existing:
                    await require_drained(conn, existing['id'])
                if existing and existing['thread_id'] != body.thread_id:
                    raise HTTPException(409, 'Saved destination topic cannot be changed; preserve its receipt history')
                # Source-only changes still verify access but never reassign the saved account.
                discovery_id = (existing['discovery_account_id']
                                if existing and body.preserve_discovery_account else body.account_id)
                row = await conn.fetchrow('''INSERT INTO destination_routes(label,peer_id,thread_id,enabled,all_sources,source_ids,verified_bot_id,full_content,discovery_account_id)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT(peer_id) DO UPDATE SET
                    label=EXCLUDED.label,enabled=EXCLUDED.enabled,all_sources=EXCLUDED.all_sources,
                    source_ids=EXCLUDED.source_ids,verified_bot_id=EXCLUDED.verified_bot_id,full_content=EXCLUDED.full_content,
                    discovery_account_id=EXCLUDED.discovery_account_id,verified_at=now(),updated_at=now()
                    RETURNING *''', body.label, body.peer_id, body.thread_id, body.enabled, body.all_sources,
                    [] if body.all_sources else body.source_ids, bot['id'], body.full_content, discovery_id)
                if existing and not body.all_sources:
                    await conn.execute('''DELETE FROM direct_media_policies
                        WHERE route_id=$1 AND NOT (source_id=ANY($2::bigint[]))''', row['id'], body.source_ids)
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',
                    request.state.principal['email'], 'destination_mapping_saved:' + json.dumps({'id': row['id'], 'sources': body.source_ids,
                    'all_sources': body.all_sources, 'full_content': body.full_content, 'enabled': body.enabled}))
    return dict(row)


@router.post('/routing/destinations/{route_id}/disable')
async def disable(route_id: int, request: Request):
    """Stop a broken secondary without requiring access to Telegram again."""
    require_owner(request)
    pool=request.app.state.pool
    async with request.app.state.runtime.lifecycle_lock:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(736294102)')
                route=await conn.fetchrow('SELECT id FROM destination_routes WHERE id=$1 FOR UPDATE',route_id)
                if route is None:
                    raise HTTPException(404,'Secondary destination not found')
                # Capture shares the routing lock. Row locks prevent a pending
                # claim from racing the check and turning into an unseen send.
                await conn.fetch("SELECT id FROM deliveries WHERE routing_id=$1 AND status IN ('pending','sending') FOR UPDATE",route_id)
                await conn.fetch("""SELECT e.id FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id
                    WHERE d.routing_id=$1 AND e.status IN ('pending','sending') FOR UPDATE OF e""",route_id)
                sending=await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM deliveries WHERE routing_id=$1 AND status='sending')
                    OR EXISTS(SELECT 1 FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id
                        WHERE d.routing_id=$1 AND e.status='sending')""",route_id)
                if sending:
                    raise HTTPException(409,'A secondary send is in progress; wait for its outcome before disabling')
                reason='Secondary destination disabled; automatic replay prohibited'
                await conn.execute("UPDATE deliveries SET status='failed',last_error=$2 WHERE routing_id=$1 AND status='pending'",route_id,reason)
                await conn.execute("""WITH stopped AS (
                    UPDATE edit_jobs e SET status='failed',last_error=$2 FROM deliveries d
                    WHERE e.delivery_id=d.id AND d.routing_id=$1 AND e.status='pending' RETURNING e.delivery_id)
                    UPDATE deliveries SET edit_status='failed' WHERE id IN(SELECT delivery_id FROM stopped)""",route_id,reason)
                await conn.execute('UPDATE destination_routes SET enabled=false,updated_at=now() WHERE id=$1',route_id)
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',
                    request.state.principal['email'],f'secondary_destination_disabled:{route_id}')
    return {'id':route_id,'enabled':False}



@router.delete('/routing/destinations/{route_id}')
async def delete(route_id: int, request: Request):
    """Remove a disabled destination. Delivery history stays; it just no longer
    points at the mapping, so nothing old can be replayed to that group."""
    require_owner(request)
    pool=request.app.state.pool
    async with request.app.state.runtime.lifecycle_lock:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(736294102)')
                route=await conn.fetchrow('SELECT id,enabled,label FROM destination_routes WHERE id=$1 FOR UPDATE',route_id)
                if route is None:
                    raise HTTPException(404,'Destination not found')
                if route['enabled']:
                    raise HTTPException(409,'Disable this destination before deleting it')
                await require_drained(conn, route_id)
                await conn.execute('UPDATE deliveries SET routing_id=NULL WHERE routing_id=$1',route_id)
                await conn.execute('DELETE FROM destination_routes WHERE id=$1',route_id)
                await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',
                    request.state.principal['email'],f'destination_deleted:{route_id}')
    return {'id':route_id,'deleted':True}
