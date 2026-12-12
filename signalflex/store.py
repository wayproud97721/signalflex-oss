"""Durable capture adapter for the collector. Requires migrated schema."""
import json
from datetime import datetime
from signalflex.media import LEGACY_IMAGE_ERROR, media_reference, media_issue
from signalflex.revisions import record_revision
from signalflex.collector import require_group_peer, require_group_message

class PostgresCaptureStore:
    def __init__(self, pool, destination_peer_id: int, destination_thread_id: int | None = None, on_commit=None, on_edit=None):
        self.pool = pool
        # Called after a new revision commits so the edit worker starts at once.
        self.on_edit = on_edit
        # Called after a new delivery row commits so the in-process delivery
        # worker can claim it at once instead of waiting for its idle poll.
        self.on_commit = on_commit
        self.destination = destination_peer_id
        if destination_thread_id is not None and (type(destination_thread_id) is not int or destination_thread_id <= 0):
            raise ValueError("Invalid destination topic")
        self.destination_thread_id = destination_thread_id

    async def checkpoint(self, account: str, peer: int) -> int | None:
        require_group_peer(peer)
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                """SELECT c.last_message_id FROM checkpoints c
                JOIN accounts a ON a.id=c.account_id
                JOIN sources s ON s.id=c.source_id
                WHERE a.label=$1 AND s.telegram_peer_id=$2""", account, peer
            )

    async def initialize(self, account, peer, message_id):
        require_group_peer(peer)
        # ON CONFLICT does not move an established recovery checkpoint.
        await self.pool.execute('''INSERT INTO checkpoints(account_id,source_id,last_message_id)
            SELECT a.id,s.id,$3 FROM accounts a
            JOIN account_sources x ON x.account_id=a.id JOIN sources s ON s.id=x.source_id
            WHERE a.label=$1 AND s.telegram_peer_id=$2 AND a.enabled AND s.enabled
            ON CONFLICT(account_id,source_id) DO NOTHING''', account, peer, message_id)

    async def capture(self, account, peer, message, *, advance=False):
        require_group_message(peer,message)
        if not getattr(message,'message',None) and media_reference(message) is None:
            # Telegram service events have no content to bridge, but ordered
            # recovery must still progress across them without creating signals.
            if advance:
                await self.pool.execute('''INSERT INTO checkpoints(account_id,source_id,last_message_id)
                    SELECT a.id,s.id,$3 FROM accounts a
                    JOIN account_sources x ON x.account_id=a.id JOIN sources s ON s.id=x.source_id
                    WHERE a.label=$1 AND s.telegram_peer_id=$2 AND a.enabled AND s.enabled
                    ON CONFLICT(account_id,source_id) DO UPDATE SET
                    last_message_id=GREATEST(checkpoints.last_message_id,EXCLUDED.last_message_id),updated_at=now()''',account,peer,message.id)
            return 0
        return await self._capture(account, peer, message, advance=advance)

    async def capture_album(self, account, peer, messages):
        require_group_peer(peer)
        for message in messages:
            require_group_message(peer,message)
        if not 1 <= len(messages) <= 10:
            raise ValueError('Unexpected album size')
        group = messages[0].grouped_id
        if not group or any(m.grouped_id != group for m in messages):
            raise ValueError('Mixed album identities')
        messages = sorted(messages, key=lambda m: m.id)
        if len({m.id for m in messages}) != len(messages):
            raise ValueError('Duplicate album member')
        members = [{'message_id':m.id,'text':m.message or '',
            'entities_json':[e.to_dict() for e in (m.entities or [])],
            'posted_at':m.date.isoformat(),'reference':media_reference(m),
            **({'source_edited_at':m.edit_date.isoformat()} if getattr(m,'edit_date',None) else {})}
            for m in messages]
        from signalflex.transport import source_reply_id
        reply = next((r for r in map(source_reply_id, messages) if r), None)
        return await self._capture(account,peer,messages[0],advance=True,group=group,reply=reply,
            reference=json.dumps({'kind':'album','members':members},default=str),checkpoint=max(m.id for m in messages))

    async def _capture(self, account, peer, message, *, advance=False,group=None,reference=None,checkpoint=None,reply=None):
        from signalflex.transport import source_reply_id
        require_group_message(peer,message)
        entities = json.dumps([e.to_dict() for e in (message.entities or [])], default=str)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    """SELECT a.id AS account_id,s.id AS source_id,s.start_after_message_id,s.start_after_at
                    FROM accounts a JOIN account_sources x ON x.account_id=a.id
                    JOIN sources s ON s.id=x.source_id
                    WHERE a.label=$1 AND s.telegram_peer_id=$2
                    AND a.enabled AND s.enabled""", account, peer)
                if row is None:
                    raise ValueError("Source/account mapping missing or disabled")
                # Serialize the archive check and insert against the retention sweep.
                await conn.execute('SELECT pg_advisory_xact_lock_shared(78241047)')
                source = row["source_id"]
                if (await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM stats_messages WHERE archived
                        AND source_id=$1 AND (telegram_message_id=$2 OR telegram_grouped_id=$3))""",
                        source, message.id, group) or
                    (row['start_after_message_id'] is not None and message.id<=row['start_after_message_id']) or
                    (row['start_after_at'] is not None and message.date<row['start_after_at'])):
                    if advance:
                        await conn.execute("""INSERT INTO checkpoints(account_id,source_id,last_message_id) VALUES($1,$2,$3)
                            ON CONFLICT(account_id,source_id) DO UPDATE SET last_message_id=GREATEST(checkpoints.last_message_id,EXCLUDED.last_message_id),updated_at=now()""",
                            row['account_id'],source,checkpoint if checkpoint is not None else message.id)
                    return 0

                conflict = 'telegram_grouped_id' if group else 'telegram_message_id'
                # Albums share both message-ID and group-ID unique indexes.
                # Handle either conflicting index under concurrent collectors.
                mid = await conn.fetchval(
                    """INSERT INTO messages(source_id,telegram_message_id,posted_at,
                    captured_at,text,entities_json,media_reference,telegram_grouped_id,captured_by_account_id,source_reply_id)
                    VALUES($1,$2,$3,now(),$4,$5,$6,$7,$8,$9)
                    ON CONFLICT DO NOTHING RETURNING id""",
                    source,message.id,message.date,message.message or "",entities,
                    reference if reference is not None else media_reference(message),group,row["account_id"],reply or source_reply_id(message))
                inserted = int(mid is not None)
                if mid is None:
                    # DO NOTHING takes no existing-message update lock. Resolve
                    # its identity, then record_revision locks advisory -> row.
                    mid=await conn.fetchval(f'SELECT id FROM messages WHERE source_id=$1 AND {conflict}=$2',source,group if group else message.id)
                    if mid is None:
                        raise ValueError('Conflicting source message and album identities')
                text = message.message or ''
                edited = getattr(message, 'edit_date', None)
                if group and not inserted:
                    # Ordered recovery starts after the checkpoint. A late suffix
                    # cannot replace earlier members, even after the quiet window.
                    # Hold the same locks, in the same order, as the edit path.
                    await conn.execute('SELECT pg_advisory_xact_lock($1::bigint)', -mid)
                    saved = await conn.fetchrow(
                        'SELECT media_reference,source_edited_at FROM messages WHERE id=$1 FOR UPDATE', mid)
                    album = json.loads(saved['media_reference'])
                    members = {item['message_id']: item for item in album['members']}
                    for item in json.loads(reference)['members']:
                        previous = members.get(item['message_id'])
                        if previous and previous.get('source_edited_at'):
                            if not item.get('source_edited_at') or datetime.fromisoformat(
                                item['source_edited_at']) <= datetime.fromisoformat(previous['source_edited_at']):
                                continue
                        elif previous and saved['source_edited_at'] and not item.get('source_edited_at'):
                            continue
                        members[item['message_id']] = item
                    if len(members) > 10:
                        raise ValueError('Unexpected album size')
                    album['members'] = [members[k] for k in sorted(members)]
                    first = album['members'][0]
                    text, entities = first['text'], json.dumps(first['entities_json'])
                    reference = json.dumps(album)
                    edited = max(filter(None, [edited, saved['source_edited_at']]), default=None)
                await record_revision(conn,mid,text,entities,reference if reference is not None else media_reference(message),edited)
                # Preserve the original primary insert/dedup contract exactly.
                await conn.execute(
                    """INSERT INTO deliveries(message_id,destination_peer_id,destination_thread_id,status,
                    attempt_count,next_attempt_at) VALUES($1,$2,$3,'pending',0,now())
                    ON CONFLICT(message_id,destination_peer_id) DO NOTHING""",
                    mid,self.destination,self.destination_thread_id)
                # Secondary routing is snapshotted only on first capture.
                # Re-reading an old source must never fan it out again.
                if inserted:
                    from signalflex.routing import routes_for_source
                    targets = await routes_for_source(conn, source, self.destination, self.destination_thread_id)
                    for target in targets:
                        if target['id'] is None:
                            continue
                        await conn.execute(
                            """INSERT INTO deliveries(message_id,destination_peer_id,destination_thread_id,routing_id,status,
                            attempt_count,next_attempt_at) VALUES($1,$2,$3,$4,'pending',0,now())
                            ON CONFLICT(message_id,destination_peer_id) DO NOTHING""",
                            mid,target['peer_id'],target['thread_id'],target['id'])
                if advance:
                    await conn.execute(
                        """INSERT INTO checkpoints(account_id,source_id,last_message_id,updated_at)
                        VALUES($1,$2,$3,now()) ON CONFLICT(account_id,source_id)
                        DO UPDATE SET last_message_id=GREATEST(checkpoints.last_message_id,
                        EXCLUDED.last_message_id),updated_at=now()""",
                        row["account_id"],source,checkpoint if checkpoint is not None else message.id)
        if inserted and self.on_commit:
            self.on_commit()
        return inserted


    async def edit(self,account,peer,message):
        require_group_message(peer,message)
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                row=await conn.fetchrow("""SELECT m.* FROM messages m JOIN sources s ON s.id=m.source_id
                    JOIN account_sources x ON x.source_id=s.id JOIN accounts a ON a.id=x.account_id
                    WHERE a.label=$1 AND s.telegram_peer_id=$2 AND a.enabled AND s.enabled
                    AND a.archived_at IS NULL AND s.archived_at IS NULL
                    AND (s.start_after_message_id IS NULL OR m.telegram_message_id>s.start_after_message_id)
                    AND (s.start_after_at IS NULL OR m.posted_at>=s.start_after_at)
                    AND (m.telegram_message_id=$3 OR ($4::bigint IS NOT NULL AND m.telegram_grouped_id=$4))""",account,peer,message.id,getattr(message,'grouped_id',None))
                if not row:return False
                await conn.execute('SELECT pg_advisory_xact_lock($1::bigint)',-row['id'])
                row=await conn.fetchrow('SELECT * FROM messages WHERE id=$1 FOR UPDATE',row['id'])
                text=message.message or ''
                entities=json.dumps([e.to_dict() for e in (message.entities or [])],default=str)
                reference=media_reference(message)
                edited=getattr(message,'edit_date',None)
                if row['telegram_grouped_id']:
                    album=json.loads(row['media_reference'])
                    member=next((m for m in album['members'] if m['message_id']==message.id),None)
                    if member is None:return False
                    previous=member.get('source_edited_at')
                    if previous and (not edited or edited.isoformat()<previous):return False
                    member.update(text=text,entities_json=json.loads(entities),reference=reference,source_edited_at=edited.isoformat() if edited else None)
                    reference=json.dumps(album,default=str)
                    text=album['members'][0]['text'];entities=json.dumps(album['members'][0]['entities_json'])
                    edited=max(filter(None,[edited,row['source_edited_at']]),default=None)
                changed = await record_revision(conn,row['id'],text,entities,reference,edited)
        if changed and self.on_edit:
            self.on_edit()
        return changed

    async def clarify_media_error(self, row_id, peer, message):
        """Only annotate old failures using the existing read. Never queue a resend."""
        require_group_message(peer, message)
        await self.pool.execute("""UPDATE deliveries d SET last_error=$1 FROM messages m
            JOIN sources s ON s.id=m.source_id
            WHERE d.message_id=m.id AND m.id=$2 AND s.telegram_peer_id=$3
            AND m.telegram_message_id=$4 AND d.status='incomplete' AND d.last_error=$5
            AND d.destination_message_id IS NULL AND coalesce(cardinality(d.destination_message_ids),0)=0
            """,
            media_issue(message), row_id, peer, message.id, LEGACY_IMAGE_ERROR)

    async def edit_candidates(self,account,peer,window_hours=24,before=None,limit=100):
        return await self.pool.fetch("""SELECT m.id,m.telegram_message_id,m.media_reference,
            EXISTS(SELECT 1 FROM deliveries d WHERE d.message_id=m.id
                AND d.status='incomplete' AND d.last_error=$6) AS needs_media_detail FROM messages m
            JOIN sources s ON s.id=m.source_id JOIN account_sources x ON x.source_id=s.id JOIN accounts a ON a.id=x.account_id
            WHERE a.label=$1 AND s.telegram_peer_id=$2 AND a.enabled AND s.enabled
            AND (s.start_after_message_id IS NULL OR m.telegram_message_id>s.start_after_message_id)
            AND (s.start_after_at IS NULL OR m.posted_at>=s.start_after_at)
            AND m.posted_at>=now()-$3::double precision*interval '1 hour'
            AND ($4::bigint IS NULL OR m.id<$4) ORDER BY m.id DESC LIMIT $5""",account,peer,max(1,min(168,window_hours)),before,min(100,limit),LEGACY_IMAGE_ERROR)
