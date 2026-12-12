"""Atomic outbox claims; ambiguous sends are quarantined."""
import asyncio
import inspect
from contextlib import asynccontextmanager


async def _finish_cleanup(task):
    """A second shutdown request must not abandon a committed claim."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return task.result()


def receipt_ids(value):
    ids = [value] if isinstance(value,int) and not isinstance(value,bool) else list(value)
    if not 1 <= len(ids) <= 100 or any(not isinstance(i,int) or isinstance(i,bool) or i<=0 for i in ids) or len(set(ids))!=len(ids):
        raise ValueError('Invalid delivery receipt IDs')
    return ids


class PostgresDeliveryStore:
    def __init__(self, pool, enabled=lambda:True, destination=lambda:None, retry_limit=lambda:20):
        self.pool = pool
        self.enabled = enabled
        self.destination = destination
        self.retry_limit = retry_limit

    @asynccontextmanager
    async def delivery_guard(self,job):
        async with self.pool.acquire() as conn:
            await conn.execute('SELECT pg_advisory_lock($1::bigint)',-job['message_id'])
            try:
                yield
            finally:
                await conn.execute('SELECT pg_advisory_unlock($1::bigint)',-job['message_id'])

    async def claim(self):
        enabled = self.enabled()
        if inspect.isawaitable(enabled):
            enabled = await enabled
        if not enabled:
            return None
        # Cancellation can arrive after the UPDATE commits but before asyncpg
        # returns its row. Only shield the claim, never the transport.
        claim = asyncio.create_task(self._claim_row())
        try:
            return await asyncio.shield(claim)
        except asyncio.CancelledError:
            job = await _finish_cleanup(claim)
            if job is not None:
                await _finish_cleanup(asyncio.create_task(self.release_unstarted(job)))
            raise

    async def _claim_row(self):
        return await self.pool.fetchrow("""
            WITH candidate AS (
                SELECT id FROM deliveries
                WHERE status='pending' AND next_attempt_at<=now()
                AND (routing_id IS NOT NULL OR $1::bigint IS NULL OR destination_peer_id=$1)
                AND EXISTS (
                    SELECT 1 FROM messages m JOIN sources s ON s.id=m.source_id
                    JOIN account_sources x ON x.source_id=s.id JOIN accounts a ON a.id=x.account_id
                    JOIN team_users u ON u.id=a.owner_user_id AND u.active
                    WHERE m.id=deliveries.message_id AND s.enabled AND a.enabled
                )
                ORDER BY (routing_id IS NOT NULL),next_attempt_at,id
                FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE deliveries d SET status='sending',
                attempt_count=attempt_count+1,claimed_at=now()
            FROM candidate c WHERE d.id=c.id
            RETURNING d.*
        """, self.destination(), timeout=5)

    async def delivered(self, job, destination_message_id):
        ids = receipt_ids(destination_message_id)
        await self.pool.execute("""
            WITH completed AS (
                UPDATE deliveries SET status='delivered',delivered_at=now(),
                destination_message_id=$2,destination_message_ids=$3,last_error=NULL,last_synced_at=now()
                WHERE id=$1 AND status='sending' RETURNING sender_type,sender_id,destination_peer_id
            )
            UPDATE alerts a SET resolved_at=now() FROM completed d
            WHERE a.kind='bot_unavailable' AND a.resolved_at IS NULL AND d.sender_type='bot'
                AND a.details->>'bot_id'=d.sender_id::text
                AND a.details->>'destination_peer_id'=d.destination_peer_id::text
        """, job["id"], ids[0],ids)

    async def skipped(self, job, reason):
        await self.pool.execute("""UPDATE deliveries SET status='skipped',last_error=$2,
            expected_message_count=NULL WHERE id=$1 AND status='sending'""", job['id'], reason)

    async def release_unstarted(self,job):
        await self.pool.execute("""UPDATE deliveries SET status='pending',claimed_at=NULL,
            attempt_count=GREATEST(attempt_count-1,0)
            WHERE id=$1 AND status='sending' AND claimed_at=$2""",job['id'],job['claimed_at'])

    async def release_flood(self,job):
        # Flood limit: nothing was sent. Keep next_attempt_at (queue order) and
        # do not count the attempt against the retry limit.
        await self.pool.execute("""UPDATE deliveries SET status='pending',claimed_at=NULL,
            attempt_count=GREATEST(attempt_count-1,0) WHERE id=$1 AND status='sending'""",job['id'])

    async def retry(self, job, delay_seconds):
        if job['attempt_count'] >= self.retry_limit():
            await self.failed(job, 'Retry limit reached')
            return
        await self.pool.execute("""
            UPDATE deliveries SET status='pending',
            next_attempt_at=now()+$2::double precision*interval '1 second'
            WHERE id=$1 AND status='sending'
        """, job["id"], max(1,delay_seconds))

    async def failed(self, job, reason):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                changed = await conn.fetchval("""UPDATE deliveries SET status='failed',last_error=$2
                    WHERE id=$1 AND status='sending' RETURNING id""", job['id'], reason)
                if changed is not None:
                    await conn.execute("""INSERT INTO alerts(kind,details)
                        VALUES('delivery_failed',jsonb_build_object('delivery_id',$1::bigint,'reason',$2::text))""", changed, reason)

    async def incomplete(self,job,reason):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                changed=await conn.fetchval("UPDATE deliveries SET status='incomplete',last_error=$2 WHERE id=$1 AND status='sending' RETURNING id",job['id'],reason)
                if changed:
                    await conn.execute("INSERT INTO alerts(kind,details) VALUES('media_incomplete',jsonb_build_object('delivery_id',$1::bigint,'reason',$2::text))",changed,reason)

    async def retry_reason(self,job,delay_seconds,reason):
        # Definitive bot unavailability keeps durable work queued; delay is bounded.
        from signalflex.delivery_bot import delivery_bot_configuration
        bot=await delivery_bot_configuration(self.pool)
        bot_id=bot.get('id') if bot else None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("UPDATE deliveries SET status='pending',next_attempt_at=now()+$2::double precision*interval '1 second',last_error=$3 WHERE id=$1 AND status='sending'",job['id'],min(86400,max(30,delay_seconds)),reason)
                await conn.execute("""INSERT INTO alerts(kind,details) SELECT 'bot_unavailable',jsonb_build_object('reason',$1::text,'bot_id',$2::bigint,'destination_peer_id',$3::bigint)
                    WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='bot_unavailable' AND resolved_at IS NULL
                    AND details->>'bot_id' IS NOT DISTINCT FROM ($2::bigint)::text
                    AND details->>'destination_peer_id'=($3::bigint)::text)""",reason,bot_id,job['destination_peer_id'])

    async def recover(self):
        # Called only after obtaining the exclusive runtime advisory lock.
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch("""UPDATE deliveries SET status='uncertain',
                    last_error='Process stopped during send; reconciliation required'
                    WHERE status='sending' RETURNING id""")
                for row in rows:
                    await conn.execute("""INSERT INTO alerts(kind,details)
                        VALUES('delivery_uncertain',jsonb_build_object('delivery_id',$1::bigint))""", row['id'])

    async def uncertain(self, job, destination_message_ids=()):
        ids = receipt_ids(destination_message_ids) if destination_message_ids else []
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                changed = await conn.fetchval("""
                    UPDATE deliveries SET status='uncertain',
                    last_error='Send outcome unknown; reconciliation required',
                    destination_message_ids=CASE WHEN cardinality($2::bigint[])>0 THEN $2 ELSE destination_message_ids END,
                    destination_message_id=CASE WHEN cardinality($2::bigint[])>0 THEN ($2::bigint[])[1] ELSE destination_message_id END
                    WHERE id=$1 AND status='sending' RETURNING id
                """, job["id"],ids)
                if changed is not None:
                    await conn.execute("""
                        INSERT INTO alerts(kind,details)
                        VALUES('delivery_uncertain',jsonb_build_object('delivery_id',$1::bigint))
                    """, changed)
