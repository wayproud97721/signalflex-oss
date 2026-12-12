"""Latest scan state plus change/error events; no invented counts or retention."""
async def interrupt_unfinished(pool):
    await pool.execute("UPDATE recovery_runs SET phase='interrupted',finished_at=now(),error_type='RuntimeRestart' WHERE phase='scanning'")


async def begin(pool,account_id,peer_id):
    return await pool.fetchval("""INSERT INTO recovery_runs(account_id,source_id,phase,checkpoint_before)
        SELECT $1,s.id,'scanning',c.last_message_id FROM sources s
        LEFT JOIN checkpoints c ON c.source_id=s.id AND c.account_id=$1
        WHERE s.telegram_peer_id=$2
        ON CONFLICT(account_id,source_id) DO UPDATE SET phase='scanning',started_at=now(),
            finished_at=NULL,recovered_count=NULL,checkpoint_before=excluded.checkpoint_before
        RETURNING id""",account_id,peer_id)


async def finish(pool,run_id,phase,error=None,*,recovered_count=None):
    if run_id is None:return
    if phase not in ('completed','failed','interrupted'):raise ValueError('Invalid recovery phase')
    if recovered_count is not None and (type(recovered_count) is not int or recovered_count<0):raise ValueError('Invalid measured recovery count')
    error_type=type(error).__name__ if error else None
    async with pool.acquire() as conn:
        async with conn.transaction():
            old=await conn.fetchrow("SELECT * FROM recovery_runs WHERE id=$1 AND phase='scanning' FOR UPDATE",run_id)
            if old is None:return
            row=await conn.fetchrow("""UPDATE recovery_runs r SET phase=$2,finished_at=now(),error_type=$3,recovered_count=$4,
                checkpoint_after=(SELECT c.last_message_id FROM checkpoints c
                    WHERE c.account_id=r.account_id AND c.source_id=r.source_id)
                WHERE r.id=$1 RETURNING *""",run_id,phase,error_type,recovered_count)
            if (row['checkpoint_after']!=old['checkpoint_before'] or error_type!=old['error_type']):
                await conn.execute("""INSERT INTO recovery_events(account_id,source_id,phase,started_at,finished_at,
                    checkpoint_before,checkpoint_after,error_type,recovered_count)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)""",row['account_id'],row['source_id'],phase,
                    row['started_at'],row['finished_at'],row['checkpoint_before'],row['checkpoint_after'],error_type,recovered_count)
