"""Append-only source revisions, with transactional duplicate suppression.

The original text/image and receipts on earlier jobs are never overwritten by an
edit. Call this using the collector's transaction connection; a nested transaction
also makes it safe when called directly with a connection.
"""
import hashlib
import json


def content_hash(text, image):
    """Length-delimited original content, distinguishing absent and empty text."""
    body = json.dumps(text, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    digest = hashlib.sha256()
    digest.update(len(body).to_bytes(8, 'big'))
    digest.update(body)
    digest.update(b'\x00' if image is None else b'\x01' + bytes(image))
    return digest.hexdigest()


def _lock_key(source_id, message_id):
    value = f'signalflex:ai-source-revision:{source_id}:{message_id}'.encode()
    return int.from_bytes(hashlib.sha256(value).digest()[:8], 'big', signed=True)


async def enqueue_source_revision(conn, *, source_id, telegram_message_id,
        source_label, text, image, mime, posted_at, own_channel=False, edited_at=None, standardized_output=False,
        source_message_ids=None, standardized_free_only=True, standardized_connection_id=None):
    """Return ``(job, created)`` for the current source version.

Repeated polls return the existing version. A later return to an older content
value is a new revision, not a duplicate. Explicit edit times prevent a delayed
older event from reverting the latest revision. Expired legacy content cannot be
compared safely, so without a newer edit time it is left untouched.
    """
    if text is None and image is None:
        raise ValueError('A source revision must contain text or an image')
    digest = content_hash(text, image)
    async with conn.transaction():
        # Serialize the archive check and insert against the retention sweep.
        await conn.execute('SELECT pg_advisory_xact_lock_shared(78241047)')
        await conn.execute('SELECT pg_advisory_xact_lock($1)', _lock_key(source_id, telegram_message_id))
        latest = await conn.fetchrow('''SELECT * FROM ai_jobs
            WHERE source_id=$1 AND telegram_message_id=$2 ORDER BY revision DESC LIMIT 1 FOR UPDATE''',
            source_id, telegram_message_id)
        if not latest:
            archived = await conn.fetchrow('''SELECT id,revision,status,source_id,telegram_message_id
                FROM stats_ai_jobs WHERE archived AND source_id=$1 AND telegram_message_id=$2
                ORDER BY revision DESC LIMIT 1''', source_id, telegram_message_id)
            if archived:
                return archived, False
        if latest:
            previous_time = latest['source_edited_at'] or latest['posted_at']
            if edited_at is not None and previous_time is not None and edited_at < previous_time:
                return latest, False
            previous_hash = latest['content_sha256']
            if previous_hash is None and (latest['input_text'] is not None or latest['image'] is not None):
                previous_hash = content_hash(latest['input_text'], latest['image'])
                latest = await conn.fetchrow('UPDATE ai_jobs SET content_sha256=$2 WHERE id=$1 RETURNING *',
                    latest['id'], previous_hash)
            if previous_hash is None and (edited_at is None or (previous_time is not None and edited_at <= previous_time)):
                return latest, False
            if digest == previous_hash:
                if edited_at is not None and (latest['source_edited_at'] is None or edited_at > latest['source_edited_at']):
                    latest = await conn.fetchrow('UPDATE ai_jobs SET source_edited_at=$2 WHERE id=$1 RETURNING *',
                        latest['id'], edited_at)
                return latest, False
        members = list(source_message_ids or (latest['source_message_ids'] if latest else []) or [telegram_message_id])
        revision = latest['revision'] + 1 if latest else 1
        root_id = (latest['root_job_id'] or latest['id']) if latest else None
        parent_id = latest['id'] if latest else None
        identity = hashlib.sha256(f'ai-source:{source_id}:{telegram_message_id}:{revision}:{digest}'.encode()).hexdigest()
        job = await conn.fetchrow('''INSERT INTO ai_jobs(origin,authorized_confirmed,source_label,
            input_text,image,image_mime,image_sha256,input_sha256,source_id,telegram_message_id,
            posted_at,own_channel,revision,root_job_id,parent_job_id,content_sha256,source_edited_at,standardized_output,
            source_message_ids,standardized_free_only,standardized_connection_id)
            VALUES('restricted_source',true,$1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17::bigint[],$18,$19) RETURNING *''',
            source_label[:200], text, image, mime, hashlib.sha256(image).hexdigest() if image is not None else None,
            identity, source_id, telegram_message_id, posted_at, own_channel, revision, root_id, parent_id, digest, edited_at, standardized_output, members, standardized_free_only, standardized_connection_id)
        if root_id is None:
            job = await conn.fetchrow('UPDATE ai_jobs SET root_job_id=id WHERE id=$1 RETURNING *', job['id'])
        return job, True
