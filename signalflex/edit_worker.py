"""Durable edit processing. Caller retains the runtime singleton lock."""
import asyncio
from signalflex.settings import operational_settings
from signalflex.delivery import RetryBeforeSend,PermanentFailure,IncompleteFailure

async def recover_edits(pool):
    async with pool.acquire() as conn:
        async with conn.transaction():
            rows=await conn.fetch("UPDATE edit_jobs SET status='uncertain',last_error='Worker stopped during edit; reconciliation required' WHERE status='sending' RETURNING delivery_id,id")
            for row in rows:
                await conn.execute("UPDATE deliveries SET edit_status='uncertain' WHERE id=$1",row['delivery_id'])
                await conn.execute("INSERT INTO alerts(kind,details) VALUES('edit_uncertain',jsonb_build_object('edit_job_id',$1::bigint))",row['id'])

async def process_edit(pool,transport,enabled):
    if not await enabled():return False
    candidate=await pool.fetchrow("""SELECT e.id,e.message_id FROM edit_jobs e JOIN deliveries d ON d.id=e.delivery_id
        JOIN messages m ON m.id=e.message_id JOIN sources s ON s.id=m.source_id
        WHERE e.status='pending' AND e.next_attempt_at<=now() AND d.status='delivered' AND s.enabled AND s.archived_at IS NULL
        AND NOT EXISTS(SELECT 1 FROM edit_jobs u WHERE u.delivery_id=e.delivery_id AND u.status='uncertain')
        ORDER BY e.id LIMIT 1""")
    if not candidate:return False
    async with pool.acquire() as conn:
        if not await conn.fetchval('SELECT pg_try_advisory_lock($1::bigint)',-candidate['message_id']):return False
        try:
            async with conn.transaction():
                job=await conn.fetchrow("SELECT * FROM edit_jobs WHERE id=$1 AND status='pending' FOR UPDATE",candidate['id'])
                if not job:return False
                latest=await conn.fetchval('SELECT revision FROM messages WHERE id=$1',job['message_id'])
                if latest!=job['revision']:
                    await conn.execute("UPDATE edit_jobs SET status='superseded' WHERE id=$1",job['id']);return True
                delivery=await conn.fetchrow('SELECT * FROM deliveries WHERE id=$1',job['delivery_id'])
                if delivery['status']!='delivered':return False
                if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM edit_jobs WHERE delivery_id=$1 AND status='uncertain')",job['delivery_id']):return False
                await conn.execute("UPDATE edit_jobs SET status='sending',attempt_count=attempt_count+1,claimed_at=now() WHERE id=$1",job['id'])
            job=dict(job)
            job['attempt_count']+=1
            try:
                if not await enabled():
                    await conn.execute("UPDATE edit_jobs SET status='pending' WHERE id=$1",job['id']);return False
                result=await transport.send(job)
            except RetryBeforeSend as exc:
                policy=(await operational_settings(pool))['policy']
                unavailable=bool(getattr(exc,'reason',None))
                status='pending' if unavailable or job['attempt_count']<policy['retry_limit'] else 'failed'
                reason=getattr(exc,'reason',None) or 'Edit retry required'
                delay=min(86400,max(30 if unavailable else 1,exc.delay_seconds,min(300,2**min(job['attempt_count'],8))))
                async with conn.transaction():
                    await conn.execute("UPDATE edit_jobs SET status=$2,next_attempt_at=now()+$3::double precision*interval '1 second',last_error=$4 WHERE id=$1",job['id'],status,delay,reason)
                    await conn.execute('UPDATE deliveries SET edit_status=$2 WHERE id=$1',job['delivery_id'],status)
                    if unavailable:await alert(conn,job,'bot_unavailable')
                    elif status=='failed':await alert(conn,job,'edit_failed')
            except IncompleteFailure as exc:
                await conn.execute("UPDATE edit_jobs SET status='incomplete',last_error=$2 WHERE id=$1",job['id'],str(exc)[:500] or 'Edited media unavailable or restricted; not synchronized')
                await conn.execute("UPDATE deliveries SET edit_status='incomplete' WHERE id=$1",job['delivery_id'])
                await alert(conn,job,'edit_incomplete')
            except PermanentFailure:
                await conn.execute("UPDATE edit_jobs SET status='failed',last_error='Edit rejected; inspect source media and destination permissions' WHERE id=$1",job['id'])
                await conn.execute("UPDATE deliveries SET edit_status='failed' WHERE id=$1",job['delivery_id'])
                await alert(conn,job,'edit_failed')
            except BaseException as exc:
                await asyncio.shield(mark_uncertain(conn,job,getattr(exc,'destination_message_ids',())))
                if isinstance(exc,asyncio.CancelledError):raise
                if not isinstance(exc,Exception):raise
            else:
                async with conn.transaction():
                    if result.get('skipped'):
                        await conn.execute("UPDATE edit_jobs SET status='superseded' WHERE id=$1",job['id'])
                    else:
                        ids=result['destination_message_ids']
                        await conn.execute("UPDATE alerts SET resolved_at=now() WHERE resolved_at IS NULL AND kind IN ('bot_unavailable','edit_failed','edit_incomplete') AND details->>'delivery_id'=$1",str(job['delivery_id']))
                        if result.get('correction_reason'):
                            await conn.execute("""UPDATE deliveries SET original_sender_type=sender_type,original_sender_id=sender_id,
                                original_destination_message_ids=COALESCE(NULLIF(destination_message_ids,ARRAY[]::bigint[]),ARRAY[destination_message_id])
                                WHERE id=$1 AND original_sender_type IS NULL""",job['delivery_id'])
                        await conn.execute("UPDATE edit_jobs SET status='synced',synced_at=now(),last_error=NULL,destination_message_ids=$2,correction_reason=$3 WHERE id=$1",job['id'],ids,result.get('correction_reason'))
                        await conn.execute("""UPDATE deliveries SET destination_message_id=$2,destination_message_ids=$3,sender_type=$4,sender_id=$5,
                            synced_revision=$6,last_synced_at=now(),edit_count=edit_count+1,edit_status='synced' WHERE id=$1""",job['delivery_id'],ids[0],ids,result['sender_type'],result['sender_id'],job['revision'])
            return True
        finally:
            await conn.execute('SELECT pg_advisory_unlock($1::bigint)',-candidate['message_id'])

async def alert(conn,job,kind):
    await conn.execute("""INSERT INTO alerts(kind,details)
        SELECT $1,jsonb_build_object('edit_job_id',$2::bigint,'delivery_id',$3::bigint)
        WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind=$1 AND resolved_at IS NULL AND details->>'delivery_id'=$3::text)""",kind,job['id'],job['delivery_id'])

async def mark_uncertain(conn,job,known_ids=()):
    async with conn.transaction():
        # Preserve confirmed correction receipts even when the album response or
        # the following persistence step was interrupted. Never erase prior IDs.
        existing=await conn.fetchval('SELECT destination_message_ids FROM edit_jobs WHERE id=$1 FOR UPDATE',job['id'])
        ids=list(existing or [])
        for value in known_ids:
            if isinstance(value,int) and not isinstance(value,bool) and value>0 and value not in ids:ids.append(value)
        await conn.execute("UPDATE edit_jobs SET status='uncertain',destination_message_ids=$2,last_error='Edit outcome unknown; reconciliation required' WHERE id=$1",job['id'],ids)
        await conn.execute("UPDATE deliveries SET edit_status='uncertain' WHERE id=$1",job['delivery_id'])
        await alert(conn,job,'edit_uncertain')

async def run_edit_worker(pool,transport,enabled,wake=None):
    while True:
        if wake is not None:
            wake.clear()
        if not await process_edit(pool,transport,enabled):
            if wake is None:
                await asyncio.sleep(.5)
                continue
            # A committed revision wakes the worker at once; the poll stays as
            # the fallback for retries that come due.
            try:
                async with asyncio.timeout(.5):
                    await wake.wait()
            except TimeoutError:
                pass
