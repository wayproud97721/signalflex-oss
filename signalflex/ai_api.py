"""Owner-only AI settings and AI input/review endpoints. API keys and providers
live in saved connections (ai_connections_api.py)."""
import base64
import binascii
import hashlib
import json
from uuid import UUID
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import AwareDatetime, BaseModel, Field
from signalflex import ai_analysis, ai_engine, ai_connections, restricted_posts, signal_format
from signalflex.ai_connections import iso as iso
from signalflex.ai_render import render_levels_chart

from signalflex.ai_examples import draft
from signalflex.ai_examples_api import router as examples_router

router = APIRouter()
router.include_router(examples_router)
IMAGE_LIMIT = 7 * 1024 * 1024
MAGIC = {b'\x89PNG\r\n\x1a\n': 'image/png', b'\xff\xd8\xff': 'image/jpeg'}


class AISettingsInput(BaseModel):
    enabled: bool | None = None
    standardized_output: bool | None = None
    standardized_free_only: bool | None = None
    standardized_connection_id: int | None = Field(default=None, gt=0)
    rule_parser_first: bool | None = None
    double_check_images: bool | None = None
    auto_send_verified: bool | None = None
    analysis_hold_uncertain: bool | None = None
    analysis_attach_own_image: bool | None = None
    analysis_attach_chart: bool | None = None
    analysis_max_age_minutes: int | None = Field(default=None, ge=5, le=1440)


class JobInput(BaseModel):
    source_label: str = Field(min_length=1, max_length=200)
    text: str | None = Field(default=None, max_length=8000)
    image_base64: str | None = Field(default=None, max_length=10_000_000)
    reconstruct_chart: bool = False
    posted_at: AwareDatetime | None = None
    authorized: bool


class SourceToggle(BaseModel):
    enabled: bool
    confirm_own_use: bool = False


class SavedReplay(BaseModel):
    replay_key: UUID


class SourceRetest(SavedReplay):
    message_id: int = Field(gt=0)
    confirmed: bool = False


@router.get('/ai/sources/{source_id}/posts')
async def source_test_posts(source_id: int, request: Request):
    from signalflex.ai_source_retest import posts
    return await posts(request, source_id)


@router.post('/ai/sources/{source_id}/retest')
async def source_retest(source_id: int, body: SourceRetest, request: Request):
    from signalflex.ai_source_retest import retest
    return await retest(request, source_id, body.message_id, body.replay_key, body.confirmed)


class Approval(BaseModel):
    output_text: str | None = Field(default=None, max_length=12000)


def image_type(data):
    for magic, mime in MAGIC.items():
        if data.startswith(magic):
            return mime
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    return None


async def public_status(pool):
    await ai_connections.import_legacy_key(pool)
    config = await ai_engine.ai_settings(pool)
    state = await ai_engine.runtime_state(pool)
    standardized = bool(config.get('standardized_output', False))
    free_only = bool(config.get('standardized_free_only', True))
    connection_id = config.get('standardized_connection_id')
    usable, configured = await restricted_posts.FreeRouter(pool).eligible()
    selected_connections = [r for r in usable if connection_id is None or r['id'] == connection_id]
    chain = [r for r in configured if connection_id is None or r['id'] == connection_id]
    primary = selected_connections[0] if selected_connections else None
    fallbacks = max(0, len(selected_connections) - 1)
    usage = await pool.fetch("""SELECT day,model,requests,succeeded,failed,quota_hits,input_tokens,output_tokens FROM ai_usage
        WHERE day>=(now() AT TIME ZONE 'America/Los_Angeles')::date-6 ORDER BY day DESC, model""")
    counts = {r['status']: r['total'] for r in await pool.fetch('SELECT status,count(*) total FROM metric_ai_jobs GROUP BY status')}
    bot_ready = await ai_engine.destination(pool) is not None
    timings = await pool.fetchrow("""SELECT
        count(*) FILTER (WHERE processing_completed_at>=processing_started_at) AS processing_samples,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM processing_completed_at-processing_started_at))
            FILTER (WHERE processing_completed_at>=processing_started_at) AS processing_median,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM processing_completed_at-processing_started_at))
            FILTER (WHERE processing_completed_at>=processing_started_at) AS processing_p95,
        count(*) FILTER (WHERE delivered_at>=posted_at) AS delivery_samples,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM delivered_at-posted_at))
            FILTER (WHERE delivered_at>=posted_at) AS delivery_median,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM delivered_at-posted_at))
            FILTER (WHERE delivered_at>=posted_at) AS delivery_p95
        FROM metric_ai_jobs WHERE standardized_output AND created_at>=now()-interval '24 hours'""")
    return {'enabled': config['enabled'], 'standardized_output': standardized,
        'free_connection_ready': bool(usable), 'standardized_free_only': free_only,
        'standardized_connection_id': connection_id, 'selected_connection_ready': bool(selected_connections),
        'available_connections': [{k: r[k] for k in ('id', 'name', 'provider', 'role', 'model')} for r in configured],
        'timings': {k: float(v) if v is not None else None for k, v in dict(timings).items()},
        'connection': primary and {'id': primary['id'], 'name': primary['name'], 'provider': primary['provider'],
            'model': primary['model'], 'status': primary['status'], 'status_message': primary['status_message']},
        'connection_ready': primary is not None, 'fallback_count': fallbacks,
        'connections': [{'id': r['id'], 'name': r['name'], 'model': r['model'], 'role': r['role'], 'status': r['status'],
            'paused_until': r['paused_until'].isoformat() if r['paused_until'] else None} for r in chain],
        'provider': primary and primary['provider'], 'model': primary and primary['model'],
        'rule_parser_first': config['rule_parser_first'], 'double_check_images': config['double_check_images'],
        'auto_send_verified': config['auto_send_verified'],
        'analysis_hold_uncertain': config['analysis_hold_uncertain'], 'analysis_max_age_minutes': config['analysis_max_age_minutes'],
        'analysis_attach_own_image': config['analysis_attach_own_image'], 'analysis_attach_chart': config['analysis_attach_chart'],
        'state': {k: state.get(k) for k in ('paused_until', 'pause_reason', 'quota_scope', 'quota_tier', 'last_success_at',
            'last_error', 'last_error_at')},
        'usage': [{**dict(r), 'day': r['day'].isoformat()} for r in usage],
        'jobs': counts, 'destination_ready': bot_ready, 'daily_app_limit': None}


@router.get('/ai/settings')
async def get_settings(request: Request):
    return await public_status(request.app.state.pool)


@router.put('/ai/settings')
async def put_settings(body: AISettingsInput, request: Request):
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(78241031)')
            config = await ai_engine.ai_settings(conn)
            for name in ('enabled', 'standardized_output', 'standardized_free_only', 'standardized_connection_id', 'rule_parser_first', 'double_check_images', 'auto_send_verified', 'analysis_hold_uncertain', 'analysis_max_age_minutes',
                    'analysis_attach_own_image', 'analysis_attach_chart'):
                if getattr(body, name) is not None:
                    config[name] = getattr(body, name)
            if 'standardized_connection_id' in body.model_fields_set:
                config['standardized_connection_id'] = body.standardized_connection_id
            if config['enabled'] and config.get('standardized_output'):
                free_only = config.get('standardized_free_only', True)
                selected = config.get('standardized_connection_id')
                if not free_only and not selected:
                    raise HTTPException(422, 'Select the exact AI connection before enabling the selected-provider route')
            if config['enabled']:
                router = restricted_posts.FreeRouter(conn, connection_id=config.get('standardized_connection_id'))
                if not (await router.eligible())[1]:
                    raise HTTPException(422, 'Select an enabled free OpenRouter model')
            await ai_engine.save_ai_settings(conn, config)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner','ai_settings_updated')")
    wake = getattr(request.app.state, 'ai_wake', None)
    if wake:
        wake.set()
    return await public_status(pool)


@router.post('/ai/jobs', status_code=201)
async def create_job(body: JobInput, request: Request):
    if body.authorized is not True:
        raise HTTPException(422, 'Confirm that you are allowed to use this input')
    text = body.text if body.text and body.text.strip() else None
    image = mime = None
    if body.image_base64:
        raw = body.image_base64.split(',', 1)[1] if body.image_base64.startswith('data:') else body.image_base64
        try:
            image = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, 'The image could not be read') from None
        if len(image) > IMAGE_LIMIT:
            raise HTTPException(413, 'Images up to 7 MB are supported')
        mime = image_type(image)
        if not mime:
            raise HTTPException(422, 'Upload a PNG, JPEG or WebP image')
    if not text and image is None:
        raise HTTPException(422, 'Add signal text, an image, or both')
    pool = request.app.state.pool
    config = await ai_engine.ai_settings(pool)
    digest = ai_engine.input_hash(text, image)
    existing = await pool.fetchval("SELECT id FROM ai_jobs WHERE input_sha256=$1 AND status NOT IN ('rejected','failed')", digest)
    if existing:
        raise HTTPException(409, f'This input is already in the AI queue as job #{existing}')
    try:
        job_id = await pool.fetchval("""INSERT INTO ai_jobs(created_by,authorized_confirmed,source_label,input_text,image,image_mime,
            image_sha256,input_sha256,reconstruct_chart,posted_at,standardized_output,standardized_free_only,standardized_connection_id) VALUES($1,true,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12) RETURNING id""",
            request.state.principal.get('id') or None, body.source_label.strip(), text, image, mime,
            hashlib.sha256(image).hexdigest() if image else None, digest, bool(body.reconstruct_chart and image is None),
            body.posted_at, bool(config.get('standardized_output', False)), bool(config.get('standardized_free_only', True)), config.get('standardized_connection_id'))
    except Exception as error:
        if type(error).__name__ == 'UniqueViolationError':
            raise HTTPException(409, 'This input is already in the AI queue') from None
        raise
    await pool.execute("UPDATE ai_jobs SET root_job_id=id WHERE id=$1 AND root_job_id IS NULL", job_id)
    await pool.execute("INSERT INTO audit_events(actor,action) VALUES('owner','ai_input_added')")
    wake = getattr(request.app.state, 'ai_wake', None)
    if wake:
        wake.set()
    return {'id': job_id, 'status': 'queued'}


def elapsed(start, end):
    return (end - start).total_seconds() if start and end and end >= start else None


def job_summary(row):
    return {'id': row['id'], 'created_at': row['created_at'].isoformat(), 'updated_at': row['updated_at'].isoformat(),
        'source_label': row['source_label'], 'status': row['status'], 'method': row['method'], 'model': row['model'],
        'has_image': row['has_image'], 'issues': json.loads(row['issues']) if isinstance(row['issues'], str) else row['issues'],
        'output_kind': row['output_kind'], 'last_error': row['last_error'], 'attempts': row['attempts'],
        'origin': row['origin'], 'own_channel': row['own_channel'],
        'standardized_output': row.get('standardized_output', False),
        'standardized_free_only': row.get('standardized_free_only', True), 'standardized_connection_id': row.get('standardized_connection_id'), 'revision': row.get('revision', 1),
        'root_job_id': row.get('root_job_id'), 'parent_job_id': row.get('parent_job_id'),
        'original_status': row.get('original_status'), 'original_message_ids': list(row.get('original_message_ids') or []),
        'original_delivered_at': iso(row.get('original_delivered_at')),
        'processing_started_at': iso(row.get('processing_started_at')), 'processing_completed_at': iso(row.get('processing_completed_at')),
        'processing_seconds': elapsed(row.get('processing_started_at'), row.get('processing_completed_at')),
        'end_to_end_seconds': elapsed(row.get('posted_at'), row.get('delivered_at')),
        'after_processing_seconds': elapsed(row.get('processing_completed_at'), row.get('delivered_at')),
        'posted_at': row['posted_at'].isoformat() if row['posted_at'] else None,
        'next_attempt_at': row['next_attempt_at'].isoformat() if row['next_attempt_at'] else None,
        'delivered_at': row['delivered_at'].isoformat() if row['delivered_at'] else None,
        'destination_message_ids': list(row['destination_message_ids'] or [])}


@router.get('/ai/jobs')
async def list_jobs(request: Request, status: str | None = None, limit: int = 50):
    rows = await request.app.state.pool.fetch("""SELECT id,created_at,updated_at,source_label,status,method,model,image IS NOT NULL has_image,
        issues,output_kind,last_error,attempts,delivered_at,destination_message_ids,origin,own_channel,posted_at,next_attempt_at,
        standardized_output,standardized_free_only,standardized_connection_id,revision,root_job_id,parent_job_id,original_status,original_message_ids,original_delivered_at,
        processing_started_at,processing_completed_at FROM ai_jobs
        WHERE ($1::text IS NULL OR status=$1) ORDER BY id DESC LIMIT $2""", status, max(1, min(limit, 200)))
    return {'jobs': [job_summary(r) for r in rows]}


async def load(request, job_id):
    row = await request.app.state.pool.fetchrow('SELECT *, image IS NOT NULL has_image FROM ai_jobs WHERE id=$1', job_id)
    if not row:
        raise HTTPException(404, 'AI job not found')
    return row


def deletable(row):
    return row['status'] in ('rejected', 'failed', 'delivered') and row['original_status'] != 'sending'


@router.delete('/ai/jobs/{job_id}')
async def delete_job(job_id: int, request: Request):
    # The router is owner-only. Lock parents before finding children so a
    # concurrent replay cannot attach a job between the check and deletion.
    async with request.app.state.pool.acquire() as conn, conn.transaction():
        pending, locked = [job_id], set()
        while pending:
            rows = await conn.fetch("""SELECT id,status,original_status FROM ai_jobs
                WHERE id=ANY($1::bigint[]) ORDER BY id FOR UPDATE""", pending)
            if len(rows) != len(pending):
                raise HTTPException(404, 'AI input no longer exists')
            if not all(deletable(row) for row in rows):
                raise HTTPException(409, 'This input or a revision is still active or awaiting review.')
            locked.update(pending)
            children = await conn.fetch("""SELECT id FROM ai_jobs WHERE
                parent_job_id=ANY($1::bigint[]) OR root_job_id=ANY($1::bigint[])""", pending)
            pending = [r['id'] for r in children if r['id'] not in locked]
        await conn.execute('DELETE FROM ai_jobs WHERE id=ANY($1::bigint[])', list(locked))
        await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",
            f'ai_job_deleted:{job_id}:{len(locked)}')
    return {'deleted': len(locked)}


@router.get('/ai/jobs/{job_id}')
async def get_job(job_id: int, request: Request):
    row = await load(request, job_id)
    extraction = row['extraction']
    return {**job_summary(row), 'can_delete': deletable(row), 'example_draft': draft(row), 'input_text': row['input_text'], 'output_text': row['output_text'],
        'signal_data': json.loads(row['signal_data']) if isinstance(row['signal_data'], str) else row['signal_data'],
        'original_last_error': row['original_last_error'], 'source_edited_at': iso(row['source_edited_at']),
        'extraction': json.loads(extraction) if isinstance(extraction, str) else extraction,
        'reconstruct_chart': row['reconstruct_chart'], 'reviewed_at': row['reviewed_at'].isoformat() if row['reviewed_at'] else None}


@router.get('/ai/jobs/{job_id}/image')
async def job_image(job_id: int, request: Request):
    row = await load(request, job_id)
    if row['image'] is None:
        raise HTTPException(404, 'This job has no image')
    return Response(bytes(row['image']), media_type=row['image_mime'], headers={'Cache-Control': 'no-store'})


@router.get('/ai/jobs/{job_id}/preview')
async def job_preview(job_id: int, request: Request):
    row = await load(request, job_id)
    if row['output_kind'] not in ('reconstructed_chart', 'analysis_chart') or not row['extraction']:
        raise HTTPException(404, 'This job has no reconstructed chart')
    extraction = json.loads(row['extraction']) if isinstance(row['extraction'], str) else row['extraction']
    try:
        return Response(render_levels_chart(extraction), media_type='image/png', headers={'Cache-Control': 'no-store'})
    except ValueError:
        raise HTTPException(422, 'No verified levels to draw') from None


async def transition(request, job_id, allowed, status, **fields):
    pool = request.app.state.pool
    sets = ', '.join(f'{name}=${i}' for i, name in enumerate(fields, 4))
    row = await pool.fetchrow(f"""UPDATE ai_jobs SET status=$2,updated_at=now(),reviewed_by=$3,reviewed_at=now(),
        next_attempt_at=now(),last_error=NULL{', ' + sets if sets else ''}
        WHERE id=$1 AND status=ANY(${len(fields) + 4}::text[]) RETURNING id,status""",
        job_id, status, request.state.principal.get('id') or None, *fields.values(), list(allowed))
    if not row:
        await load(request, job_id)
        raise HTTPException(409, 'This job changed state; refresh and try again')
    await pool.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)', 'owner', 'ai_job_' + status)
    if not await pool.fetchval("SELECT EXISTS(SELECT 1 FROM ai_jobs WHERE status='needs_review' AND issues<>'[]'::jsonb)"):
        await ai_engine.resolve_alert(pool, 'ai_review_needed')
    wake = getattr(request.app.state, 'ai_wake', None)
    if wake:
        wake.set()
    return dict(row)


@router.post('/ai/jobs/{job_id}/approve')
async def approve(job_id: int, body: Approval, request: Request):
    row = await load(request, job_id)
    if row['output_kind'] is None:
        raise HTTPException(409, 'This job has not been processed yet')
    text = body.output_text.strip() if body.output_text is not None else row['output_text']
    if restricted_posts.reproduces_input(row, text):
        raise HTTPException(422, 'Write a short analysis in your own words before approving')
    if row['output_kind'] == 'text' and not text:
        raise HTTPException(422, 'The message text is empty')
    return await transition(request, job_id, ('needs_review',), 'approved', output_text=text)


@router.post('/ai/jobs/{job_id}/reject')
async def reject(job_id: int, request: Request):
    return await transition(request, job_id, ('needs_review', 'queued', 'failed', 'uncertain'), 'rejected')


@router.post('/ai/jobs/{job_id}/retry')
async def retry(job_id: int, request: Request):
    """Re-run extraction for a failed job, or process a queued one now instead of
    waiting for its back-off. Delivery is never retried from here."""
    return await transition(request, job_id, ('failed', 'queued'), 'queued', attempts=0)


def saved_reading(extraction, text):
    # Only the internal validator creates these markers. Re-cleaning its
    # filtered result as raw model output loses sparse level numbers and evidence.
    if extraction.get('_verified_levels') is True:
        return dict(extraction)
    return ai_analysis.clean(extraction, source_text=text)


@router.post('/ai/jobs/{job_id}/resend')
async def resend(job_id: int, request: Request, body: SavedReplay | None = None):
    """Replay a legacy saved input through standardized processing when enabled;
    otherwise resend saved analysis without changing the original record."""
    row = await load(request, job_id)
    extraction = row['extraction']
    extraction = json.loads(extraction) if isinstance(extraction, str) else extraction
    config = await ai_engine.ai_settings(request.app.state.pool) if body or not row.get('standardized_output') else {}
    if body and not config.get('standardized_output'):
        raise HTTPException(409, 'Enable standardized processing before replaying a saved input')
    if (body or not row.get('standardized_output')) and config.get('standardized_output'):
        if row['status'] not in ('delivered', 'failed', 'rejected'):
            raise HTTPException(409, 'Only finished inputs can be replayed')
        if not row['input_text'] and row['image'] is None:
            raise HTTPException(409, 'Original input has expired')
        if row['image_sha256'] and row['image'] is None:
            raise HTTPException(409, 'Original image has expired; text-only replay is not allowed')
        pool = request.app.state.pool
        replay_key = f'standardized-replay-v2:{job_id}:{body.replay_key}' if body else f'standardized-replay-v1:{job_id}'
        digest = hashlib.sha256(replay_key.encode()).hexdigest()
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock($1)', 79000000 + job_id)
                existing = await conn.fetchval('SELECT id FROM ai_jobs WHERE input_sha256=$1', digest)
                if existing:
                    return {'id': existing, 'status': 'already_queued'}
                replay = await conn.fetchval('''INSERT INTO ai_jobs(created_by,authorized_confirmed,
                    source_label,input_text,image,image_mime,image_sha256,input_sha256,posted_at,
                    source_id,source_message_ids,parent_job_id,standardized_output,standardized_free_only,
                    standardized_connection_id) VALUES($1,true,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,true,$12,$13) RETURNING id''',
                    request.state.principal.get('id') or None, row['source_label'], row['input_text'],
                    row['image'], row['image_mime'], row['image_sha256'], digest, row['posted_at'],
                    row['source_id'], list(row['source_message_ids'] or ([row['telegram_message_id']] if row['telegram_message_id'] else [])),
                    job_id, bool(config.get('standardized_free_only', True)), config.get('standardized_connection_id'))
                await conn.execute('UPDATE ai_jobs SET root_job_id=id,origin=$2,sender_trusted=$3 WHERE id=$1',
                    replay, 'restricted_source' if row['source_id'] or row['origin'] == 'restricted_source' else 'owner_upload',
                    row['sender_trusted'])
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)", f'ai_standardized_replay:{job_id}:{replay}')
        return {'id': replay, 'status': 'queued'}
    if row.get('standardized_output'):
        if not extraction or (row.get('original_status') != 'delivered' and row.get('origin') != 'restricted_source'):
            raise HTTPException(409, 'A confirmed original delivery and saved analysis are required; originals are never replayed by this action')
        from signalflex.ai_standardized import machine_data
        from signalflex.ai_review_route import safe_reading
        issues = json.loads(row['issues']) if isinstance(row['issues'], str) else (row['issues'] or [])
        item = safe_reading(saved_reading(extraction, row['input_text']), issues)
        text = signal_format.render(item, issues, row['source_label'], row['posted_at'],
                                    delivery=True, source_text=row['input_text'], image=row['image'] is not None)
        return await transition(request, job_id, ('delivered', 'failed', 'rejected'), 'approved',
            output_text=text, output_kind='text', signal_data=json.dumps(machine_data(item, issues, dict(row))))
    if row['origin'] != 'restricted_source' or not extraction or extraction.get('kind') == 'other':
        raise HTTPException(409, 'Only a restricted-channel analysis with a saved reading can be resent')
    item = saved_reading(extraction, row['input_text'])
    issues = json.loads(row['issues']) if isinstance(row['issues'], str) else (row['issues'] or [])
    from signalflex.ai_review_route import safe_reading
    text = signal_format.render(safe_reading(item, issues), issues, row['source_label'], row['posted_at'],
                                delivery=True, source_text=row['input_text'], image=row['image'] is not None)
    # The source may have been recognised as the owner's channel after this post was read.
    own = bool(row['own_channel']) or bool(row['source_id'] and await request.app.state.pool.fetchval(
        'SELECT ai_own_channel FROM sources WHERE id=$1', row['source_id']))
    kind = ai_engine.analysis_output_kind({**dict(row), 'own_channel': own}, item, await ai_engine.ai_settings(request.app.state.pool))
    return await transition(request, job_id, ('delivered', 'failed', 'rejected'), 'approved', output_text=text, output_kind=kind,
        own_channel=own)


@router.post('/ai/jobs/{job_id}/mark-delivered')
async def mark_delivered(job_id: int, request: Request):
    """Owner confirms an uncertain send did reach the group."""
    return await transition(request, job_id, ('uncertain',), 'delivered')


@router.get('/ai/sources')
async def analysis_sources(request: Request):
    """Copy-restricted sources (and any already opted in) with their private AI analysis switch."""
    rows = await request.app.state.pool.fetch("""SELECT s.id,s.title,s.copying_restricted,s.ai_analysis,s.ai_own_channel,a.label AS account,
        c.last_polled_at AS last_checked,c.last_message_id,
        (SELECT count(*) FROM ai_source_drops d WHERE d.source_id=s.id) AS dropped,
        (SELECT count(*) FROM metric_ai_jobs j WHERE j.source_id=s.id AND j.status='delivered') AS delivered,
        (SELECT max(j.posted_at) FROM metric_ai_jobs j WHERE j.source_id=s.id) AS last_post
        FROM sources s LEFT JOIN account_sources x ON x.source_id=s.id LEFT JOIN accounts a ON a.id=x.account_id
        LEFT JOIN ai_source_checkpoints c ON c.source_id=s.id
        WHERE s.archived_at IS NULL AND s.copying_restricted ORDER BY s.id""")
    return {'sources': [{**dict(r), 'last_checked': r['last_checked'].isoformat() if r['last_checked'] else None,
        'last_post': r['last_post'].isoformat() if r['last_post'] else None} for r in rows]}


@router.put('/ai/sources/{source_id}')
async def toggle_analysis_source(source_id: int, body: SourceToggle, request: Request):
    if body.enabled and not body.confirm_own_use:
        raise HTTPException(422, 'Confirm that your own account is a member and the analysis is for your private group only')
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("""UPDATE sources SET ai_analysis=$2 WHERE id=$1 AND archived_at IS NULL
                RETURNING id,title,ai_analysis""", source_id, body.enabled)
            if not row:
                raise HTTPException(404, 'Source not found')
            if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM account_sources WHERE source_id=$1)', source_id):
                raise HTTPException(409, 'This source has no collector account')
            # Turning on (again) starts from the newest post, never the backlog.
            await conn.execute('DELETE FROM ai_source_checkpoints WHERE source_id=$1', source_id)
            await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)', request.state.principal.get('email') or 'owner',
                f"ai_analysis_{'on' if body.enabled else 'off'}:{source_id}")
    return dict(row)
