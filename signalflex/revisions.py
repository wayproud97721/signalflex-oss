"""Canonical revision identity; no content is exposed through this module."""
import hashlib
import json

def content_hash(text,entities,media):
    if isinstance(entities,str):entities=json.loads(entities)
    if isinstance(media,str):
        try:media=json.loads(media)
        except ValueError:pass
    def media_content(value):
        if isinstance(value,list):return [media_content(item) for item in value]
        if isinstance(value,dict):return {key:media_content(item) for key,item in value.items() if key!='source_edited_at'}
        # Album members hold encoded native-media references.
        if isinstance(value,str) and value.startswith('{'):
            try:return media_content(json.loads(value))
            except ValueError:pass
        return value
    media=media_content(media)
    raw=json.dumps({'text':text,'entities':entities,'media':media},sort_keys=True,separators=(',',':'),ensure_ascii=False,default=str)
    return hashlib.sha256(raw.encode()).hexdigest()

async def record_revision(conn,message_id,text,entities,media,edited_at=None):
    await conn.execute('SELECT pg_advisory_xact_lock($1::bigint)',-message_id)
    row=await conn.fetchrow('SELECT * FROM messages WHERE id=$1 FOR UPDATE',message_id)
    old_hash=content_hash(row['text'],row['entities_json'],row['media_reference'])
    # Seed legacy/current snapshot lazily without changing unknown sender identity.
    await conn.execute('''INSERT INTO message_revisions(message_id,revision,text,entities_json,media_reference,content_hash,source_edited_at)
        VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING''',message_id,row['revision'],row['text'],row['entities_json'],row['media_reference'],old_hash,row['source_edited_at'])
    new_hash=content_hash(text,entities,media)
    if new_hash==old_hash or (row['source_edited_at'] and (not edited_at or edited_at<row['source_edited_at'])):
        await conn.execute('UPDATE messages SET content_hash=$2,source_edited_at=CASE WHEN $3::timestamptz IS NOT NULL AND (source_edited_at IS NULL OR source_edited_at<$3) THEN $3 ELSE source_edited_at END,media_reference=CASE WHEN $4 THEN $5 ELSE media_reference END WHERE id=$1',message_id,old_hash,edited_at if new_hash==old_hash else None,new_hash==old_hash,media)
        return False
    revision=row['revision']+1
    await conn.execute('''INSERT INTO message_revisions(message_id,revision,text,entities_json,media_reference,content_hash,source_edited_at)
        VALUES($1,$2,$3,$4,$5,$6,$7)''',message_id,revision,text,entities,media,new_hash,edited_at)
    await conn.execute('''UPDATE messages SET revision=$2,text=$3,entities_json=$4,media_reference=$5,content_hash=$6,source_edited_at=$7 WHERE id=$1''',message_id,revision,text,entities,media,new_hash,edited_at)
    await conn.execute("UPDATE edit_jobs SET status='superseded' WHERE message_id=$1 AND status='pending'",message_id)
    await conn.execute('''INSERT INTO edit_jobs(delivery_id,message_id,revision)
        SELECT id,message_id,$2 FROM deliveries WHERE message_id=$1 AND status='delivered' ON CONFLICT DO NOTHING''',message_id,revision)
    await conn.execute("UPDATE deliveries SET edit_status='pending' WHERE message_id=$1 AND status='delivered'",message_id)
    return True
