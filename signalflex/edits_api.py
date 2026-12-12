"""Scoped edit metadata and explicit owner reconciliation; no signal bodies."""
from fastapi import APIRouter,Request,HTTPException
from pydantic import BaseModel,Field
from signalflex.auth import visible_account_ids,require_owner
from signalflex.delivery_bot import delivery_bot_configuration
router=APIRouter()

@router.get('/edits')
async def edits(request:Request,status:str|None=None):
    scope=await visible_account_ids(request)
    rows=await request.app.state.pool.fetch('''SELECT j.id,j.delivery_id,j.message_id,j.revision,j.status,j.attempt_count,
        j.next_attempt_at,j.claimed_at,j.synced_at,j.last_error,j.correction_reason,j.destination_message_ids,
        j.expected_message_count,j.planned_sender_id,j.planned_destination_peer_id,j.planned_destination_thread_id,j.operation,
        s.title,s.id AS source_id,m.captured_by_account_id,r.source_edited_at,
        extract(epoch FROM j.synced_at-r.source_edited_at) AS latency_seconds
        FROM edit_jobs j JOIN messages m ON m.id=j.message_id JOIN sources s ON s.id=m.source_id
        JOIN message_revisions r ON r.message_id=j.message_id AND r.revision=j.revision
        WHERE ($1::bigint[] IS NULL OR m.captured_by_account_id=ANY($1)) AND ($2::text IS NULL OR j.status=$2)
        ORDER BY j.id DESC LIMIT 100''',scope,status)
    return [dict(r) for r in rows]

@router.post('/edits/{job_id}/retry')
async def retry(job_id:int,request:Request):
    require_owner(request)
    async with request.app.state.runtime.lifecycle_lock:
        async with request.app.state.pool.acquire() as conn:
            async with conn.transaction():
                row=await conn.fetchrow('''SELECT d.*,j.delivery_id FROM edit_jobs j,messages m,deliveries d,sources source
                    WHERE j.id=$1 AND j.message_id=m.id AND j.delivery_id=d.id
                    AND source.id=m.source_id
                    AND (source.start_after_message_id IS NULL OR m.telegram_message_id>source.start_after_message_id)
                    AND (source.start_after_at IS NULL OR m.posted_at>=source.start_after_at)
                    AND j.last_error IS DISTINCT FROM 'Fresh start; automatic replay prohibited'
                    AND d.last_error IS DISTINCT FROM 'Fresh start; automatic replay prohibited'
                    AND j.revision=m.revision AND j.status IN ('failed','incomplete') AND d.status='delivered'
                    AND j.last_error IS DISTINCT FROM 'Configuration changed; automatic replay prohibited'
                    FOR UPDATE OF j,d''',job_id)
                if not row:raise HTTPException(409,'Only a latest-revision failure with unchanged routing after the fresh-start cutoff can be retried')
                if row['routing_id'] is not None:
                    from signalflex.management import original_route_verified
                    valid = await original_route_verified(conn,row)
                else:
                    # Preserve the legacy retry contract; transport verifies the
                    # sending bot before the external side effect.
                    peer = await conn.fetchval("SELECT value FROM app_settings WHERE key='destination'")
                    thread = await conn.fetchval("SELECT value FROM app_settings WHERE key='destination_thread_id'")
                    valid = (peer == str(row['destination_peer_id']) and
                             (int(thread) if thread is not None else None) == row['destination_thread_id'])
                if not valid:
                    raise HTTPException(409,'Delivery routing changed; automatic replay prohibited')
                await conn.execute("UPDATE edit_jobs SET status='pending',next_attempt_at=now(),attempt_count=0,last_error=NULL WHERE id=$1",job_id)
                await conn.execute("UPDATE deliveries SET edit_status='pending' WHERE id=$1",row['delivery_id'])
                await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'edit_retry:{job_id}')
    return {'queued':True}

class Reconcile(BaseModel):
    destination_message_ids:list[int]=Field(min_length=1,max_length=100)
    sender_id:int=Field(gt=0)
    reason:str=Field(min_length=5,max_length=500)

@router.post('/edits/{job_id}/reconcile')
async def reconcile(job_id:int,body:Reconcile,request:Request):
    require_owner(request)
    ids=body.destination_message_ids
    if len(set(ids))!=len(ids) or any(x<=0 for x in ids):raise HTTPException(422,'Distinct positive bot receipt IDs are required')
    bot=await delivery_bot_configuration(request.app.state.pool)
    if not bot or bot['id']!=body.sender_id:raise HTTPException(409,'Confirm receipts belonging to the configured delivery bot')
    async with request.app.state.pool.acquire() as conn:
        async with conn.transaction():
            message_id=await conn.fetchval('SELECT message_id FROM edit_jobs WHERE id=$1',job_id)
            if message_id is None:raise HTTPException(404,'Edit job not found')
            await conn.execute('SELECT pg_advisory_xact_lock($1::bigint)',-message_id)
            job=await conn.fetchrow("SELECT * FROM edit_jobs WHERE id=$1 AND status='uncertain' FOR UPDATE",job_id)
            if not job:raise HTTPException(409,'Only uncertain edits require reconciliation')
            if not job['expected_message_count'] or len(ids)!=job['expected_message_count']:
                raise HTTPException(409,'Confirm every receipt from the persisted edit plan; partial or unknown plans cannot be reconciled')
            if body.sender_id!=job['planned_sender_id']:
                raise HTTPException(409,'Receipts must belong to the bot that performed this edit')
            delivery=await conn.fetchrow('SELECT destination_peer_id,destination_thread_id FROM deliveries WHERE id=$1',job['delivery_id'])
            if (delivery['destination_peer_id']!=job['planned_destination_peer_id'] or
                    delivery['destination_thread_id']!=job['planned_destination_thread_id']):
                raise HTTPException(409,'Edit destination does not match the persisted plan')
            known=list(job['destination_message_ids'] or [])
            if (job['operation']=='edit' and ids!=known) or (job['operation']=='correction' and ids[:len(known)]!=known) or job['operation'] not in ('edit','correction'):
                raise HTTPException(409,'Preserve the complete ordered receipt mapping and all known receipts')
            await conn.execute("UPDATE edit_jobs SET status='synced',synced_at=now(),destination_message_ids=$2,last_error=NULL WHERE id=$1",job_id,ids)
            await conn.execute('''UPDATE deliveries SET original_sender_type=COALESCE(original_sender_type,sender_type),
                original_sender_id=COALESCE(original_sender_id,sender_id),original_destination_message_ids=COALESCE(original_destination_message_ids,destination_message_ids),
                sender_type='bot',sender_id=$2,destination_message_id=$3,destination_message_ids=$4,
                synced_revision=$5,edit_status='synced',last_synced_at=now(),edit_count=edit_count+1 WHERE id=$1''',job['delivery_id'],body.sender_id,ids[0],ids,job['revision'])
            await conn.execute("INSERT INTO audit_events(actor,action) VALUES($1,$2)",request.state.principal['email'],f'edit_receipts_confirmed:{job_id}')
    return {'reconciled':True}
