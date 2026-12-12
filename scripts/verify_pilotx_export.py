"""Dedicated PostgreSQL exporter integration; all HTTP requests remain mocked."""
import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import os
import secrets
from urllib.parse import urlsplit
from uuid import uuid4

import asyncpg
import httpx

from signalflex.ai_revisions import enqueue_source_revision
from signalflex.migrate import migrate
from signalflex.pilotx_webhook import export_once, export_restricted_once


async def main():
    url = os.environ['TEST_DATABASE_URL']
    if not urlsplit(url).path.endswith('_test'):
        raise ValueError('Dedicated *_test database required')
    os.environ['DATABASE_URL'] = url
    os.environ['PILOTX_WEBHOOK_ENABLED'] = 'true'
    await migrate()
    conn = await asyncpg.connect(url)
    tx = conn.transaction()
    await tx.start()
    try:
        await conn.execute('UPDATE sources SET enabled=false')
        await conn.execute("DELETE FROM app_settings WHERE key='external_effects_suspended'")
        await conn.execute('DELETE FROM pilotx_export_activation')
        source = await conn.fetchval('''INSERT INTO sources(title,telegram_peer_id,ai_analysis)
            VALUES($1,$2,true) RETURNING id''', 'synthetic-' + uuid4().hex, -secrets.randbelow(10**12)-1)
        now = datetime.now(UTC)
        old = now - timedelta(days=1)
        original = 'BUY GOLD ENTRY 100 SL 90 TP 120'
        mid = await conn.fetchval('''INSERT INTO messages(source_id,telegram_message_id,posted_at,text)
            VALUES($1,1,$2,$3) RETURNING id''', source, now, original)
        await conn.execute('''INSERT INTO message_revisions
            (message_id,revision,text,entities_json,content_hash,created_at)
            VALUES($1,1,$2,'[]','synthetic',$3)''', mid, original, old)
        key = secrets.token_bytes(32)
        seen = set()
        nonces = set()
        payloads = []

        def receive(request):
            stamp, nonce = request.headers['X-SF-Timestamp'], request.headers['X-SF-Nonce']
            expected = hmac.new(key, f'{stamp}.{nonce}.'.encode()+request.content, hashlib.sha256).hexdigest()
            assert hmac.compare_digest(expected, request.headers['X-SF-Signature'])
            assert nonce not in nonces
            nonces.add(nonce)
            payload = json.loads(request.content)
            payloads.append(payload)
            identity = (payload['source_id'], payload['message_id'], payload['version'])
            if identity in seen:
                return httpx.Response(409, json={'reason':'duplicate'})
            seen.add(identity)
            return httpx.Response(202, json={'signal_id':'synthetic'})

        async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
            assert await export_once(conn, client, 'https://example.invalid/signals', key) == 0
            # Later source edit is a new version; no original historical replay.
            await conn.execute('''INSERT INTO message_revisions
                (message_id,revision,text,entities_json,content_hash)
                VALUES($1,2,$2,'[]','synthetic-edit')''', mid, original)
            # An unsent revision must not cross over to the regular exporter
            # after its source becomes protected.
            await conn.execute('UPDATE sources SET enabled=false,copying_restricted=true WHERE id=$1', source)
            assert await export_once(conn, client, 'https://example.invalid/signals', key) == 0
            assert not payloads
            await conn.execute('UPDATE sources SET enabled=true,copying_restricted=false WHERE id=$1', source)
            assert await export_once(conn, client, 'https://example.invalid/signals', key) == 1
            assert await export_once(conn, client, 'https://example.invalid/signals', key) == 0
            job, _ = await enqueue_source_revision(conn, source_id=source, telegram_message_id=1,
                source_label='Synthetic', text=original, image=None, mime=None, posted_at=now)
            extraction = dict(symbol='GOLD', direction='BUY', entry_price='100', stop_loss='90', take_profits=['120'])
            await conn.execute("UPDATE ai_jobs SET status='approved',revision=2,extraction=$2::jsonb WHERE id=$1",
                               job['id'], json.dumps(extraction))
            assert await export_restricted_once(conn, client, 'https://example.invalid/signals', key) == 1
            assert await export_restricted_once(conn, client, 'https://example.invalid/signals', key) == 0
            assert len(seen) == 1  # same source message across both routes, not a second trade
            assert payloads[0]['rule_parse']['entry'] == ['100']
            assert payloads[-1]['ai_extract']['verified'] is False
            assert payloads[-1]['original_text'] == original
            assert await conn.fetchval('SELECT count(*) FROM pilotx_ai_export_receipts WHERE job_id=$1', job['id']) == 1
            await conn.execute('DELETE FROM ai_jobs WHERE id=$1', job['id'])  # retention remains safe
        # A poison row must not starve later revisions, and retries must wait durably.
        for revision in (3, 4, 5):
            await conn.execute("""INSERT INTO message_revisions
                (message_id,revision,text,entities_json,content_hash)
                VALUES($1,$2,$3,'[]',$4)""", mid, revision, original, f'synthetic-{revision}')
        retry_nonces = []
        def resilience(request):
            payload = json.loads(request.content)
            revision = payload['version']
            if revision == 3:
                return httpx.Response(409, text='not JSON')
            if revision == 4:
                retry_nonces.append(request.headers['X-SF-Nonce'])
                return httpx.Response(503) if len(retry_nonces) == 1 else httpx.Response(409, json={'reason':'duplicate'})
            return httpx.Response(202)
        async with httpx.AsyncClient(transport=httpx.MockTransport(resilience)) as client:
            assert await export_once(conn, client, 'https://example.invalid/signals', key) == 1
            states = await conn.fetch('SELECT revision,status FROM pilotx_export_receipts WHERE message_id=$1 AND revision>=3 ORDER BY revision', mid)
            assert [(r['revision'],r['status']) for r in states] == [(3,'failed'),(4,'retry'),(5,'accepted')]
            assert await conn.fetchval("SELECT count(*) FROM alerts WHERE kind='pilotx_export_failed'") >= 1
            assert await export_once(conn, client, 'https://example.invalid/signals', key) == 0
            await conn.execute("UPDATE pilotx_export_receipts SET retry_after=now()-interval '1 second' WHERE message_id=$1 AND revision=4", mid)
            assert await export_once(conn, client, 'https://example.invalid/signals', key) == 1
            assert len(set(retry_nonces)) == 2
            assert await conn.fetchval('SELECT status FROM pilotx_export_receipts WHERE message_id=$1 AND revision=4', mid) == 'accepted'
        print('PostgreSQL exporter migrations, activation boundary, HMAC, route identity, receipts, retry/backoff, terminal alerts and retention: PASS')
    finally:
        await tx.rollback()
        await conn.close()


if __name__ == '__main__':
    asyncio.run(main())
