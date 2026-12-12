"""Owner-only approval and management of reusable extraction examples."""
from typing import Annotated
from fastapi import APIRouter, HTTPException, Request, Query, Path
from pydantic import BaseModel, ConfigDict, Field
from cryptography.fernet import InvalidToken

from signalflex.ai_examples import decode, source_bound, validate_pair
from signalflex.auth import require_owner
from signalflex.secrets import encrypt

router = APIRouter()
ItemID = Annotated[int, Path(gt=0, le=2**63 - 1)]


class ExampleInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)
    input_text: str = Field(min_length=1, max_length=1200)
    approved_output: str = Field(min_length=1, max_length=1200)
    notes: str = Field(default='', max_length=240)
    approved: bool


class Toggle(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool


def encode(body, restricted):
    if not body.approved:
        raise HTTPException(422, 'Review and approve the example before saving.')
    try:
        validate_pair(body, restricted)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    return encrypt(body.input_text), encrypt(body.approved_output), encrypt(body.notes) if body.notes else None


async def audit(conn, request, action, item_id):
    await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',
        request.state.principal['email'], f'ai_example_{action}:{item_id}')


@router.get('/ai/examples')
async def examples(request: Request, source_id: int | None = Query(None, ge=0, le=2**63 - 1),
                   before: int | None = Query(None, gt=0, le=2**63 - 1)):
    require_owner(request)
    pool = request.app.state.pool
    owner = request.state.principal['id']
    rows = await pool.fetch("""SELECT id,source_id,input_text,approved_output,notes,enabled,updated_at
        FROM ai_examples WHERE created_by=$1
        AND ($2::bigint IS NULL OR coalesce(source_id,0)=$2)
        AND ($3::bigint IS NULL OR id<$3) ORDER BY id DESC LIMIT 31""", owner, source_id, before)
    sources = await pool.fetch("""SELECT DISTINCT s.id,s.title FROM ai_examples e JOIN sources s ON e.source_id=s.id
        WHERE e.created_by=$1 ORDER BY s.title,s.id""", owner)
    items = []
    for row in rows[:30]:
        try:
            pair = decode(row)
        except (InvalidToken, KeyError, ValueError):
            pair = {'unreadable': True}
        items.append({'id': row['id'], 'source_id': row['source_id'], 'enabled': row['enabled'],
                      'updated_at': row['updated_at'].isoformat(), **pair})
    return {'examples': items, 'sources': [dict(s) for s in sources],
            'next': items[-1]['id'] if len(rows) > 30 else None}


@router.post('/ai/jobs/{job_id}/examples', status_code=201)
async def create(job_id: ItemID, body: ExampleInput, request: Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            # Never let a client re-scope a restricted example to all sources.
            job = await conn.fetchrow("""SELECT origin,source_id,source_message_ids,telegram_message_id FROM ai_jobs WHERE id=$1 AND authorized_confirmed
                AND status IN ('approved','needs_review','delivered') AND output_text IS NOT NULL FOR SHARE""", job_id)
            if not job:
                raise HTTPException(409, 'This job has no available result to review.')
            source = job['source_id']
            if source_bound(job) and (not source or not await conn.fetchval(
                    'SELECT id FROM sources WHERE id=$1 AND archived_at IS NULL FOR SHARE', source)):
                raise HTTPException(409, 'This source is no longer available.')
            fields = encode(body, source is not None)
            item_id = await conn.fetchval("""INSERT INTO ai_examples(created_by,source_id,input_text,approved_output,notes)
                VALUES($1,$2,$3,$4,$5) RETURNING id""", request.state.principal['id'], source, *fields)
            await audit(conn, request, 'created', item_id)
    return {'id': item_id}


async def owned(conn, request, example_id):
    row = await conn.fetchrow('SELECT source_id FROM ai_examples WHERE id=$1 AND created_by=$2 FOR UPDATE',
                               example_id, request.state.principal['id'])
    if not row:
        raise HTTPException(404, 'Example not found.')
    return row


@router.put('/ai/examples/{example_id}')
async def edit(example_id: ItemID, body: ExampleInput, request: Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            row = await owned(conn, request, example_id)
            fields = encode(body, row['source_id'] is not None)
            await conn.execute("""UPDATE ai_examples SET input_text=$2,approved_output=$3,notes=$4,updated_at=now()
                WHERE id=$1""", example_id, *fields)
            await audit(conn, request, 'updated', example_id)
    return {'id': example_id}


@router.patch('/ai/examples/{example_id}')
async def toggle(example_id: ItemID, body: Toggle, request: Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await owned(conn, request, example_id)
            await conn.execute('UPDATE ai_examples SET enabled=$2,updated_at=now() WHERE id=$1', example_id, body.enabled)
            await audit(conn, request, 'enabled' if body.enabled else 'disabled', example_id)
    return {'id': example_id, 'enabled': body.enabled}


@router.delete('/ai/examples/{example_id}')
async def delete(example_id: ItemID, request: Request):
    require_owner(request)
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            await owned(conn, request, example_id)
            await conn.execute('DELETE FROM ai_examples WHERE id=$1', example_id)
            await audit(conn, request, 'deleted', example_id)
    return {'id': example_id, 'deleted': True}
