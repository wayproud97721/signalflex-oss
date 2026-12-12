"""Send immutable revisions as new Edited bot replies to the original signal."""
import asyncio
import json
from contextlib import AsyncExitStack
from datetime import datetime
from signalflex.transport import content, chunks, caption_index, filtered_parts, selected_file, MAPPED_POST, ALL_MEDIA
from signalflex.media_policy import policy_sql
from signalflex.bot_delivery import verified_bot,configured_thread
from signalflex.media import native_image,photo_file,MediaUnavailable,IncompleteFailure
from signalflex.delivery import PermanentFailure,RetryBeforeSend,DeliveryOutcomeUnknown


class EditTransport:
    def __init__(self,pool,clients):
        self.pool,self.clients=pool,clients

    async def send(self,job):
        row=await self.pool.fetchrow(f'''SELECT r.*,s.copying_restricted,{MAPPED_POST} AS mapped,{policy_sql("d.routing_id")},m.revision AS latest_revision,m.telegram_message_id,m.source_id,
            s.telegram_peer_id,s.title,m.posted_at,d.destination_peer_id,d.destination_thread_id,d.routing_id,d.destination_message_ids,
            d.sender_type,d.sender_id,d.synced_revision,d.destination_message_id,d.original_destination_message_ids,d.original_sender_type,
            previous.media_reference AS previous_media_reference
            FROM edit_jobs j JOIN deliveries d ON d.id=j.delivery_id JOIN messages m ON m.id=j.message_id
            JOIN sources s ON s.id=m.source_id JOIN message_revisions r ON r.message_id=m.id AND r.revision=j.revision
            LEFT JOIN message_revisions previous ON previous.message_id=m.id AND previous.revision=d.synced_revision
            WHERE j.id=$1''',job['id'])
        if row is None:
            raise PermanentFailure('Edit revision mapping unavailable')
        if row.get('copying_restricted'):
            return {'skipped':True, 'revision':row['revision']}
        if row['revision']!=row['latest_revision'] or row['synced_revision']>=row['revision']:
            return {'skipped':True,'revision':row['revision']}
        destination=row['destination_peer_id']
        thread=row['destination_thread_id']
        if row.get('routing_id') is not None:
            from signalflex.routing import assert_route
            route=await assert_route(self.pool,row['routing_id'],destination,thread,row['source_id'])
            row=dict(row);row['text_only']=not route.get('full_content',False)
        else:
            configured=await self.pool.fetchval("SELECT value FROM app_settings WHERE key='destination'")
            if str(destination)!=configured:
                raise PermanentFailure('Configuration changed; automatic replay prohibited')
            if thread != await configured_thread(self.pool):
                raise PermanentFailure('Configuration changed; automatic replay prohibited')
        allowed = row.get('media_allowed')
        if allowed is not None and (not allowed or (
                'text' not in allowed and row['media_reference'] == row['previous_media_reference'])):
            # An edit to a hidden caption must not duplicate the unchanged attachment.
            return {'skipped':True,'revision':row['revision']}
        bot=await verified_bot(self.pool)
        accounts=await self.pool.fetch('''SELECT a.label FROM accounts a JOIN team_users u ON u.id=a.owner_user_id AND u.active
            JOIN account_sources x ON x.account_id=a.id JOIN sources s ON s.id=x.source_id
            WHERE a.enabled AND s.enabled AND x.source_id=$1''',row['source_id'])
        collector=next((self.clients[a['label']] for a in accounts if a['label'] in self.clients),None)
        if collector is None: raise RetryBeforeSend(30)
        original_ids=list((row['original_destination_message_ids'] if row['original_sender_type'] is not None else row['destination_message_ids']) or [])
        if not original_ids and row['original_sender_type'] is None and row['destination_message_id'] is not None:
            original_ids=[row['destination_message_id']]
        if not original_ids or type(original_ids[0]) is not int or original_ids[0]<=0:
            raise IncompleteFailure('Original destination receipt unavailable for Edited reply')
        reason='Edited reply to original signal'
        async with AsyncExitStack() as cleanup:
            try:
                parts=await self.prepare(dict(row),collector,cleanup,correction=reason)
                if not parts and (row.get('text_only') or row.get('media_allowed') is not None):
                    return {'skipped':True,'revision':row['revision']}
                ids=await self.correction(job,bot,destination,parts,reason,reply_to=original_ids[0],thread_id=thread)
                return {'destination_message_ids':ids,'sender_type':'bot','sender_id':bot.expected_id,
                    'revision':row['revision'],'correction_reason':reason}
            except MediaUnavailable as exc:
                raise IncompleteFailure(str(exc)) from None

    async def prepare(self,row,collector,cleanup,correction=None):
        source=await collector.get_entity(row['telegram_peer_id'])
        if getattr(source,'noforwards',False): raise IncompleteFailure('Source restricts copying')
        reference=row['media_reference']
        snapshot=json.loads(reference) if reference and reference.startswith('{') else {}
        album=snapshot.get('kind')=='album'
        members=snapshot.get('members',[]) if album else [row]
        if album and not 1<=len(members)<=10: raise IncompleteFailure('Invalid album snapshot')
        media_parts=[];text_parts=[]
        text_only=row.get('text_only',row.get('routing_id') is not None)
        exact = row.get('routing_id') is not None or row.get('mapped', False)
        if exact and not text_only and row.get('media_allowed') is None:
            row = dict(row, media_allowed=ALL_MEDIA)
        if row.get('media_allowed') is not None:
            ids = [m['message_id'] for m in members] if album else [row['telegram_message_id']]
            fetched = await collector.get_messages(source, ids=ids)
            if not isinstance(fetched, (list, tuple)):
                fetched = [fetched]
            if len(fetched) != len(ids):
                raise IncompleteFailure('Original revision media unavailable')
            files, tails = filtered_parts(row, members, fetched, album, attribution=not exact and not text_only,
                                           correction=bool(correction))
            for original, upload, text, entities in files:
                path = await cleanup.enter_async_context(selected_file(collector, original, upload))
                media_parts.append({'kind':'media','path':str(path),'text':text,'entities':entities,
                                    'upload':upload,'photo':upload == 'photo'})
            return media_parts + [{'kind':'text','text':t,'entities':e} for t,e in tails]
        captioned=caption_index(members) if album else 0
        for index,item in enumerate(members):
            member=dict(item)
            original=await collector.get_messages(source,ids=member['message_id'] if album else row['telegram_message_id'])
            if original is None: raise IncompleteFailure('Original revision media unavailable')
            if getattr(original,'noforwards',False): raise IncompleteFailure('Source restricts copying')
            if album:
                member.update(title=row['title'],posted_at=datetime.fromisoformat(member['posted_at']))
            text,entities=content(member,attribution=not exact and not text_only and index==captioned)
            if text_only:
                if text.strip():
                    text_parts.extend({'kind':'text','text':t,'entities':e} for t,e in chunks(text,entities))
                continue
            if correction and not exact and index==captioned:
                prefix='Edited\n\n'
                shift=len(prefix.encode('utf-16-le'))//2
                for entity in entities: entity.offset+=shift
                text=prefix+text
            split=chunks(text,entities,1024 if reference else 4096)
            if reference:
                native_image(original,member['reference'] if album else reference,album=album)
                path=await cleanup.enter_async_context(photo_file(collector,original))
                media_parts.append({'kind':'media','path':str(path),'text':split[0][0],'entities':split[0][1],
                    'photo':bool(getattr(original,'photo',None))})
                split=split[1:]
            text_parts.extend({'kind':'text','text':text,'entities':entities} for text,entities in split)
        return media_parts+text_parts

    async def plan(self,job,bot,destination,parts,operation,ids,thread_id=None):
        if not 1 <= len(parts) <= 100:
            raise IncompleteFailure('Revision exceeds supported multipart size')
        await self.pool.execute("""UPDATE edit_jobs SET expected_message_count=$2,planned_sender_id=$3,
            planned_destination_peer_id=$4,operation=$5,destination_message_ids=$6,planned_destination_thread_id=$7 WHERE id=$1""",
            job['id'],len(parts),bot.expected_id,destination,operation,list(ids),thread_id)

    async def correction(self,job,bot,destination,parts,reason,*,reply_to,thread_id=None):
        known=[]
        await self.plan(job,bot,destination,parts,'correction',[],thread_id)
        await self.pool.execute('UPDATE edit_jobs SET correction_reason=$2 WHERE id=$1',job['id'],reason)
        async def persist():
            await self.pool.execute('UPDATE edit_jobs SET destination_message_ids=$2 WHERE id=$1',job['id'],known)
        try:
            media=[p for p in parts if p['kind']=='media']
            if media:
                if media[0].get('upload') == 'sticker':
                    result = [await bot.send_sticker(destination, media[0]['path'], reply_to=reply_to,
                                                     message_thread_id=thread_id)]
                else:
                    uploads = [p['upload'] for p in media] if media[0].get('upload') else None
                    result=await bot.send_file(destination,[p['path'] for p in media],caption=[p['text'] for p in media],
                        formatting_entities=[p['entities'] for p in media],reply_to=reply_to,message_thread_id=thread_id,
                        as_photo=all(p.get('photo') for p in media), **({'media_types':uploads} if uploads else {}))
                known=[r.id for r in result]
                await persist()
                if len(known)!=len(media) or len(set(known))!=len(known) or any(not isinstance(i,int) or i<=0 for i in known):
                    raise DeliveryOutcomeUnknown(known)
            for part in parts:
                if part['kind']!='text': continue
                receipt=await bot.send_message(destination,part['text'],formatting_entities=part['entities'],reply_to=reply_to,message_thread_id=thread_id)
                if not isinstance(receipt.id,int) or receipt.id<=0 or receipt.id in known:
                    raise DeliveryOutcomeUnknown(known)
                known.append(receipt.id)
                await persist()
            return known
        except asyncio.CancelledError as exc:
            exc.destination_message_ids=tuple(known)
            raise
        except Exception as exc:
            extra=list(getattr(exc,'destination_message_ids',()))
            if known or extra or isinstance(exc,DeliveryOutcomeUnknown):
                raise DeliveryOutcomeUnknown(list(dict.fromkeys(known+extra))) from None
            raise
