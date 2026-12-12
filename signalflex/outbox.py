"""Atomic outbox claims; ambiguous sends are quarantined."""
import asyncio
import inspect
from copy import copy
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
    def __init__(self, pool, enabled=lambda:True, destination=lambda:None, retry_limit=lambda:20, *, parallel=False):
        self.pool = pool
        self.enabled = enabled
        self.destination = destination
        self.retry_limit = retry_limit
        self.parallel = parallel
        self.secondary = None

    def lanes(self):
        # Both workers use the same bot-wide cooldown, but a network stall
        # at a secondary destination cannot block the primary (or vice versa).
        main, extra = copy(self), copy(self)
        main.secondary, extra.secondary = False, True
        main.parallel = extra.parallel = False
        return main, extra

    @asynccontextmanager
    async def delivery_guard(self,job):
        async with self.pool.acquire() as conn:
            await conn.execute('SELECT pg_advisory_lock_shared($1::bigint)',-job['message_id'])
            try:
                yield
            finally:
                await conn.execute('SELECT pg_advisory_unlock_shared($1::bigint)',-job['message_id'])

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
                AND ($2::boolean IS NULL OR (routing_id IS NOT NULL) = $2)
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
        """, self.destination(), self.secondary, timeout=5)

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

        if job.get('routing_id') is None and job.get('message_id') is not None:
            from signalflex.signal_ledger import record_receipt
            await record_receipt(self.pool, 'direct', job['id'])

    async def refresh_media(self, job, fresh):
        '''Only an unsent, still-owned claim may replace a stale media snapshot.'''
        from signalflex.revisions import record_revision
        if job['attempt_count'] >= self.retry_limit():
            await self.incomplete(job, 'Source media kept changing before upload')
            return
        async with self.pool.acquire() as conn, conn.transaction():
            if not await conn.fetchval('SELECT pg_try_advisory_xact_lock($1::bigint)', -job['message_id']):
                # Another destination can still be uploading the previous
                # version. Release this lane rather than stall unrelated jobs.
                await conn.execute('''UPDATE deliveries SET status='pending',claimed_at=NULL,
                    attempt_count=GREATEST(0,attempt_count-1),next_attempt_at=now()+interval '1 second'
                    WHERE id=$1 AND status='sending' AND claimed_at=$2
                    AND destination_message_id IS NULL AND cardinality(destination_message_ids)=0''',
                    job['id'], job['claimed_at'])
                return
            revision = await conn.fetchval('''SELECT m.revision FROM messages m JOIN deliveries d ON d.message_id=m.id
                WHERE m.id=$1 AND d.id=$2 AND d.claimed_at=$3 AND d.status='sending'
                AND d.destination_message_id IS NULL AND cardinality(d.destination_message_ids)=0
                FOR UPDATE OF d''', job['message_id'], job['id'], job['claimed_at'])
            if revision is None:
                # No known-unsent claim. Never requeue a partial send.
                await conn.execute('''UPDATE deliveries SET status='uncertain' WHERE id=$1
                    AND claimed_at=$2 AND status='sending' ''', job['id'], job['claimed_at'])
                return
            if revision == fresh.revision:
                changed = await record_revision(conn, job['message_id'], *fresh.snapshot)
                if not changed:
                    # A later source edit is already recorded. Never roll it back.
                    await conn.execute('''UPDATE deliveries SET next_attempt_at=now()+interval '1 second',
                        status='pending',claimed_at=NULL WHERE id=$1 AND status='sending' AND claimed_at=$2''',
                        job['id'], job['claimed_at'])
                    return
            # Re-read fresh permissions, filters and the newest durable version.
            await conn.execute('''UPDATE deliveries SET status='pending', claimed_at=NULL,
                next_attempt_at=now() WHERE id=$1 AND claimed_at=$2 AND status='sending' ''',
                job['id'], job['claimed_at'])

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
