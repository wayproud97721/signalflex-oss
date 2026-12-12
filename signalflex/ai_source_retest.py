"""Explicit owner TEST reads; never move a live source checkpoint."""
import asyncio
import hashlib
from fastapi import HTTPException
from signalflex import ai_analysis, ai_engine, restricted_posts
from signalflex.collector import require_group_message


async def source_client(request, source_id):
    source = next((r for r in await ai_analysis.enabled_sources(request.app.state.pool)
                   if r['id'] == source_id), None)
    if source is None:
        raise HTTPException(404, 'Enabled AI source not found')
    runtime = request.app.state.runtime
    try:
        await runtime.verify_ownership()
    except Exception:
        raise HTTPException(503, 'Collector is not ready; retry later') from None
    client = runtime.clients.get(source['label'])
    if client is None:
        raise HTTPException(409, 'Source collector is not connected')
    return source, client


async def posts(request, source_id):
    source, client = await source_client(request, source_id)
    peer = int(source['telegram_peer_id'])
    try:
        messages = await asyncio.wait_for(client.get_messages(peer, limit=50), 15)
        result = []
        for m in messages:
            require_group_message(peer, m)
            if ai_analysis.expects_image(m) and not getattr(m, 'grouped_id', None):
                result.append({'id': m.id, 'caption': (m.message or '')[:240], 'posted_at': m.date.isoformat()})
        return {'posts': result}
    except Exception:
        raise HTTPException(502, 'Could not read source posts; no test was queued') from None


async def retest(request, source_id, message_id, replay_key, confirmed):
    if not confirmed:
        raise HTTPException(422, 'Confirm one historical TEST delivery')
    pool = request.app.state.pool
    config = await ai_engine.ai_settings(pool)
    if not config.get('enabled') or not config.get('standardized_output'):
        raise HTTPException(409, 'Enable standardized AI processing first')
    source, client = await source_client(request, source_id)
    digest = hashlib.sha256(f'source-test:{source_id}:{message_id}:{replay_key}'.encode()).hexdigest()
    existing = await pool.fetchval('SELECT id FROM ai_jobs WHERE input_sha256=$1', digest)
    if existing:
        return {'id': existing, 'status': 'already_queued'}
    peer = int(source['telegram_peer_id'])
    try:
        message = await asyncio.wait_for(client.get_messages(peer, ids=message_id), 15)
        if message is None:
            raise ValueError('Missing post')
        require_group_message(peer, message)
        if getattr(message, 'grouped_id', None) or not ai_analysis.expects_image(message):
            raise ValueError('Select one standalone image')
        image, mime = await asyncio.wait_for(ai_analysis.image_of(client, message), 20)
        if image is None:
            raise ValueError('Original image unavailable')
        trusted = await restricted_posts.trusted_sender(client, peer, message)
        text = message.message or None
        if text and len(text) > 8000:
            raise ValueError('Caption too long')
    except Exception:
        raise HTTPException(502, 'Original standalone image could not be read; nothing queued') from None
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock(hashtext($1))', digest)
            existing = await conn.fetchval('SELECT id FROM ai_jobs WHERE input_sha256=$1', digest)
            if existing:
                return {'id': existing, 'status': 'already_queued'}
            job = await conn.fetchval('''INSERT INTO ai_jobs(created_by,authorized_confirmed,source_label,
                input_text,image,image_mime,image_sha256,input_sha256,posted_at,source_id,source_message_ids,
                standardized_output,standardized_free_only,standardized_connection_id)
                VALUES($1,true,$2,$3,$4,$5,$6,$7,$8,$9,$10,true,$11,$12) RETURNING id''',
                request.state.principal.get('id') or None, f'TEST — {source["title"]}'[:200], text,
                image, mime, hashlib.sha256(image).hexdigest(), digest, message.date, source_id,
                [message_id], bool(config.get('standardized_free_only', True)), config.get('standardized_connection_id'))
            await conn.execute("UPDATE ai_jobs SET root_job_id=id,origin='restricted_source',sender_trusted=$2 WHERE id=$1", job, trusted)
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES('owner',$1)",
                               f'ai_source_test:{source_id}:{message_id}:{job}')
    wake = getattr(request.app.state, 'ai_wake', None)
    if wake:
        wake.set()
    return {'id': job, 'status': 'queued'}
