"""Conservative Telegram transport: never retry an ambiguous send."""
import json
import asyncio
import copy
import logging
from datetime import datetime, timezone
from contextlib import AsyncExitStack
from telethon import errors, types, utils
from signalflex.delivery import RetryBeforeSend, PermanentFailure, DeliveryOutcomeUnknown, DeliverySkipped
from signalflex.media import native_image, native_sticker, sticker_kind, photo_file, MediaUnavailable, IncompleteFailure
from signalflex.bot_delivery import verified_bot,configured_thread
from signalflex.direct_timing import measure_media
from signalflex.media import filtered_kind, other_snapshot, refreshed_media
from signalflex.delivery import MediaChanged
from signalflex.media_policy import MediaKind
from typing import get_args


# Both copies of a mapped post share the original formatting. Other Main
# sources retain their legacy attribution and content preferences.
MAPPED_POST = 'EXISTS (SELECT 1 FROM deliveries mirror WHERE mirror.message_id=m.id AND mirror.routing_id IS NOT NULL)'
ALL_MEDIA = get_args(MediaKind)
from signalflex.media_policy import policy_sql

log = logging.getLogger(__name__)
SOURCE_READ_TIMEOUT = 45
MEDIA_DOWNLOAD_TIMEOUT = 60


def content(row, attribution=True):
    entities = row['entities_json']
    if isinstance(entities, str):
        entities = json.loads(entities)
    restored = []
    for entry in entities:
        entry = dict(entry)
        name = entry.pop('_')
        if not name.startswith('MessageEntity'):
            raise PermanentFailure('Unsupported formatting entity')
        cls = getattr(types, name, None)
        if cls is None:
            raise PermanentFailure('Unsupported formatting entity')
        restored.append(cls(**entry))
    if not attribution:
        return row['text'], restored
    age = max(0, int((datetime.now(timezone.utc) - row['posted_at']).total_seconds()))
    suffix = '\n\nFrom Source: ' + row['title']
    if age >= 60:
        suffix += f'\nPosted {age} seconds ago'
    return row['text'] + suffix, restored


def chunks(text, entities, first_limit=4096):
    """Split at Unicode code points and rebase intersecting UTF-16 entities."""
    result, start, offset, limit = [], 0, 0, first_limit
    while start < len(text):
        end, units = start, 0
        while end < len(text):
            size = 2 if ord(text[end]) > 0xffff else 1
            if units + size > limit:
                break
            units += size
            end += 1
        clipped = []
        for entity in entities:
            left, right = max(offset, entity.offset), min(offset + units, entity.offset + entity.length)
            if left < right:
                item = copy.copy(entity)
                item.offset, item.length = left - offset, right - left
                clipped.append(item)
        result.append((text[start:end], clipped))
        start, offset, limit = end, offset + units, 4096
    return result or [('', [])]


def caption_index(members):
    """The album member that carries the caption and the one attribution line."""
    return next((i for i, m in enumerate(members) if (m.get('text') or '').strip()), 0)


def source_reply_id(message):
    """The source message this one replies to, ignoring bare forum-topic roots."""
    header = getattr(message, 'reply_to', None)
    target = getattr(header, 'reply_to_msg_id', None)
    if not isinstance(target, int) or isinstance(target, bool) or target <= 0:
        return None
    if getattr(header, 'forum_topic', False) and not getattr(header, 'reply_to_top_id', None):
        return None
    return target


def filtered_parts(row, members, fetched, album, *, attribution, correction=False):
    """Select source data once, consistently for first sends and edited replies."""
    allowed = row['media_allowed']
    files, tails = [], []
    captioned = caption_index(members)
    for index, (item, source) in enumerate(zip(members, fetched, strict=True)):
        wanted = item['message_id'] if album else row['telegram_message_id']
        if source is None or getattr(source, 'id', None) != wanted:
            raise IncompleteFailure('Original message unavailable; not sent partially')
        reference = item['reference'] if album else row['media_reference']
        kind, upload = filtered_kind(source, reference, album)
        text, entities = '', []
        if 'text' in allowed and (item['text'] or '').strip():
            member = dict(item)
            if album:
                member.update(title=row['title'], posted_at=datetime.fromisoformat(item['posted_at']))
            text, entities = content(member, attribution=attribution and index == captioned)
        if kind not in allowed:
            upload = None
        elif kind in ('other', 'poll'):
            snapshot = other_snapshot(source.media)
            if not snapshot:
                raise IncompleteFailure('This Telegram attachment cannot be safely copied')
            text = (text + '\n\n' if text else '') + snapshot
        if not upload and not text:
            continue
        if correction and attribution and text and index == captioned:
            for entity in entities:
                entity.offset += 8
            text = 'Edited\n\n' + text
        if upload == 'sticker':
            native_sticker(source, reference)
            files.append((source, upload, '', []))
        elif upload:
            split = chunks(text, entities, 1024)
            files.append((source, upload, *split[0]))
            tails.extend(split[1:])
            continue
        if text:
            tails.extend(chunks(text, entities))
    return files, tails


def selected_file(client, message, upload):
    return photo_file(client, message, sticker=upload == 'sticker',
                      document_upload=upload not in (None, 'photo', 'sticker'))


class TelegramTransport:
    def __init__(self, pool, clients):
        self.pool, self.clients = pool, clients

    async def send(self, job):
        row = await self.pool.fetchrow(f'''SELECT m.*,s.telegram_peer_id,s.title,s.copying_restricted,{MAPPED_POST} AS mapped,{policy_sql("$2::bigint")}
            FROM messages m JOIN sources s ON s.id=m.source_id WHERE m.id=$1''', job['message_id'], job.get('routing_id'))
        if row.get('copying_restricted'):
            raise DeliverySkipped('Restricted sources are not copied directly')
        exact = job.get('routing_id') is not None or row.get('mapped', False)
        accounts = await self.pool.fetch('''SELECT a.label FROM accounts a JOIN team_users u ON u.id=a.owner_user_id AND u.active
            JOIN account_sources x ON x.account_id=a.id JOIN sources s ON s.id=x.source_id
            WHERE a.enabled AND s.enabled AND x.source_id=$1''', row['source_id'])
        client = next((self.clients[r['label']] for r in accounts if r['label'] in self.clients), None)
        if client is None:
            raise RetryBeforeSend(30)
        text_only = False
        thread=job.get('destination_thread_id')
        if job.get('routing_id') is not None:
            from signalflex.routing import assert_route
            route = await assert_route(self.pool,job['routing_id'],job['destination_peer_id'],thread,row['source_id'])
            text_only = not route.get('full_content', False)
        else:
            destination_setting=await self.pool.fetchval("SELECT value FROM app_settings WHERE key='destination'")
            if destination_setting is None or str(job['destination_peer_id'])!=destination_setting:
                raise PermanentFailure('Destination configuration changed; historical delivery requires review')
            if thread != await configured_thread(self.pool):
                raise PermanentFailure('Configuration changed; automatic replay prohibited')
        if exact and not text_only and row.get('media_allowed') is None:
            row = dict(row, media_allowed=ALL_MEDIA)
        if row.get('media_allowed') == []:
            raise DeliverySkipped('Direct filter: all content types disabled')
        async def parent_receipt(source_message_id):
            # Keep the source's reply link when the parent signal was delivered
            # to this destination; album parents match any member id.
            if source_message_id is None:
                return None
            return await self.pool.fetchval('''SELECT d.destination_message_id FROM messages m
                JOIN deliveries d ON d.message_id=m.id
                WHERE m.source_id=$1 AND d.destination_peer_id=$2 AND d.status='delivered'
                AND d.destination_thread_id IS NOT DISTINCT FROM $4::bigint
                AND d.destination_message_id IS NOT NULL
                AND (m.telegram_message_id=$3 OR (m.media_reference LIKE '{%' AND
                    m.media_reference::jsonb->'members' @> jsonb_build_array(jsonb_build_object('message_id',$3::bigint))))
                ORDER BY d.id LIMIT 1''', row['source_id'], job['destination_peer_id'], source_message_id,thread)
        async def persist_receipts():
            if known_ids:
                await self.pool.execute(
                    "UPDATE deliveries SET destination_message_id=$2,destination_message_ids=$3 WHERE id=$1 AND status='sending'",
                    job['id'], known_ids[0], list(known_ids))

        send_started = False
        known_ids = []
        try:
            reference = row['media_reference']
            snapshot = json.loads(reference) if reference and reference.startswith('{') else {}
            is_album = snapshot.get('kind') == 'album'
            members = snapshot.get('members',[]) if is_album else [dict(row)]
            if is_album and not 1 <= len(members) <= 10:
                raise PermanentFailure('Invalid album snapshot')
            originals, texts, formats, tails = [], [], [], []
            sticker = False
            captioned = caption_index(members) if is_album else 0
            # One request for every album member instead of one per member.
            wanted = [m['message_id'] for m in members] if is_album else [row['telegram_message_id']]
            async with asyncio.timeout(SOURCE_READ_TIMEOUT):
                # Both read-only requests use the configured peer. Gate file
                # downloads and all sends on the fresh permissions and IDs.
                peer = row['telegram_peer_id']
                sender, source, fetched = await asyncio.gather(
                    verified_bot(self.pool),
                    client.get_entity(peer), client.get_messages(peer, ids=wanted),
                    return_exceptions=True)
            if isinstance(sender, BaseException):
                raise sender
            if isinstance(source, BaseException):
                raise source
            if source is None or getattr(source, 'noforwards', False):
                raise IncompleteFailure('Source restricts copying')
            if isinstance(fetched, BaseException):
                raise fetched
            fetched = list(fetched) if isinstance(fetched, (list, tuple)) else [fetched]
            if any(getattr(item, 'peer_id', None) is not None and
                   utils.get_peer_id(item.peer_id) != peer for item in fetched):
                raise IncompleteFailure('Original source mismatch; not sent partially')
            if len(fetched) != len(wanted):
                raise IncompleteFailure('Original message unavailable; not sent partially')
            if reference:
                refresh = refreshed_media(row, members, fetched, is_album)
                if refresh:
                    if job.get('destination_message_id') or job.get('destination_message_ids'):
                        raise DeliveryOutcomeUnknown(job.get('destination_message_ids') or [job['destination_message_id']])
                    raise MediaChanged(row.get('revision', 1), refresh)
            uploads = None
            allowed = row.get('media_allowed')
            poll = (not is_album and isinstance(getattr(fetched[0], 'media', None), types.MessageMediaPoll)
                    and ('poll' in allowed if allowed is not None else not text_only))
            if poll:
                if getattr(fetched[0], 'id', None) != wanted[0]:
                    raise IncompleteFailure('Original poll unavailable')
                filtered_kind(fetched[0], reference, False)
                originals.append(fetched[0])
                text_only = False
            elif allowed is not None:
                files, tails = filtered_parts(row, members, fetched, is_album, attribution=not exact and not text_only)
                if not files and not tails:
                    raise DeliverySkipped('Direct filter: no selected content in this post')
                uploads = [kind for _, kind, _, _ in files]
                sticker = uploads == ['sticker']
                text_only = not files
                for original, _, text, entities in files:
                    originals.append(original)
                    texts.append(text)
                    formats.append(entities)
            else:
                for index, member in enumerate(members):
                    original = fetched[index]
                    if original is None or getattr(original, 'id', wanted[index]) != wanted[index]:
                        raise IncompleteFailure('Original message unavailable; not sent partially')
                    if getattr(original,'noforwards',False):
                        raise IncompleteFailure('Source restricts copying')
                    if is_album:
                        member = {**member,'title':row['title'],'posted_at':datetime.fromisoformat(member['posted_at'])}
                        if not text_only:
                            native_image(original,member['reference'],album=True)
                    elif reference and not text_only and sticker_kind(original):
                        native_sticker(original,reference)
                        sticker = True
                    elif reference and not text_only:
                        native_image(original,reference)
                    text, entities = content(member, attribution=not exact and not text_only and index == captioned)
                    if text_only:
                        if text.strip():
                            tails.extend(chunks(text, entities))
                        originals.append(original)
                        continue
                    parts = chunks(text, entities, 1024 if reference else 4096)
                    text, entities = parts[0]
                    tails.extend(parts[1:])
                    originals.append(original)
                    texts.append(text)
                    formats.append(entities)
            destination = job['destination_peer_id']
            reply_to = await parent_receipt(next((r for r in map(source_reply_id, fetched) if r), None))
            if sticker and uploads is None:
                # A sticker carries no caption: it goes alone, exactly as in the
                # source, with no attribution text message after it.
                tails = []
            if text_only and not tails:
                raise DeliverySkipped('Text-only destination: no text or caption')
            expected_count = len(tails) if text_only else (len(originals) if reference else 1) + len(tails)
            await self.pool.execute("UPDATE deliveries SET expected_message_count=$2,sender_type='bot',sender_id=$3,synced_revision=$4 WHERE id=$1",
                job['id'], expected_count,sender.expected_id,row.get('revision',1))
            if poll:
                send_started = True
                sent = await sender.send_poll(destination, originals[0].media, reply_to=reply_to, message_thread_id=thread)
                if type(getattr(sent, 'id', None)) is not int or sent.id <= 0:
                    raise DeliveryOutcomeUnknown()
                known_ids = [sent.id]
                await persist_receipts()
            elif sticker:
                async with AsyncExitStack() as stack:
                    async with asyncio.timeout(MEDIA_DOWNLOAD_TIMEOUT):
                        path = await stack.enter_async_context(photo_file(client, originals[0], sticker=True))
                    send_started = True
                    sent = await sender.send_sticker(destination, str(path), message_thread_id=thread,
                        reply_to=reply_to, allow_missing_reply=True)
                receipt = getattr(sent,'id',None)
                if not isinstance(receipt,int) or isinstance(receipt,bool) or receipt<=0:
                    raise DeliveryOutcomeUnknown([])
                known_ids = [receipt]
                await persist_receipts()
            elif reference and not text_only:
                async with AsyncExitStack() as stack:
                    timing = stack.enter_context(measure_media(len(originals), getattr(sender, 'identity_age', 'na')))
                    # Collector downloads permitted originals; only Bot API uploads to destination.
                    # Download album photos in parallel; order is preserved.
                    # Every download finishes (or fails) before any error is
                    # raised, so the stack cleans up each temporary file.
                    async with asyncio.timeout(MEDIA_DOWNLOAD_TIMEOUT):
                        paths = await asyncio.gather(
                            *(stack.enter_async_context(selected_file(client, m, uploads[i] if uploads else None))
                              for i, m in enumerate(originals)), return_exceptions=True)
                    error = next((p for p in paths if isinstance(p, BaseException)), None)
                    if error is not None:
                        raise error
                    timing.downloaded()
                    # A member may have arrived during download. Do not send
                    # a prefix: release the job so ordered recovery can extend
                    # the same durable snapshot before a fresh attempt.
                    group = row.get('telegram_grouped_id')
                    if is_album and group and len(wanted) < 10:
                        async with asyncio.timeout(SOURCE_READ_TIMEOUT):
                            newer = await client.get_messages(peer, min_id=max(wanted), reverse=True, limit=10)
                        if any(getattr(m, 'grouped_id', None) == group for m in newer):
                            raise RetryBeforeSend(3)
                    media = [str(path) for path in paths]
                    send_started = True
                    sent = await sender.send_file(destination, media if is_album else media[0],message_thread_id=thread,
                        caption=texts if is_album else texts[0],
                        formatting_entities=formats if is_album else formats[0],
                        as_photo=all(getattr(m, 'photo', None) for m in originals),
                        **({'media_types':uploads} if uploads else {}),
                        reply_to=reply_to, allow_missing_reply=True, parse_mode=None)
                responses = sent if isinstance(sent,(list,tuple)) else [sent]
                ids = [getattr(item,'id',None) for item in responses]
                known_ids = list(dict.fromkeys(i for i in ids if isinstance(i,int) and not isinstance(i,bool) and i>0))
                await persist_receipts()
                if len(ids) != len(originals) or len(known_ids) != len(originals):
                    raise DeliveryOutcomeUnknown(known_ids)
            elif not text_only:
                tails.insert(0,(texts[0],formats[0]))
            for position, (text, entities) in enumerate(tails):
                send_started = True
                # Only the first message of a text-only signal carries the reply link.
                link = reply_to if (text_only or not reference) and position == 0 else None
                sent = await sender.send_message(destination,text,formatting_entities=entities,parse_mode=None,link_preview=False,
                    message_thread_id=thread,reply_to=link,allow_missing_reply=True)
                receipt = getattr(sent,'id',None)
                if not isinstance(receipt,int) or isinstance(receipt,bool) or receipt<=0 or receipt in known_ids:
                    raise DeliveryOutcomeUnknown(known_ids)
                known_ids.append(receipt)
                await persist_receipts()
            return known_ids if len(known_ids)>1 else known_ids[0]
        except asyncio.CancelledError as exc:
            # Telethon cancels pending RPC futures when a collector disconnects.
            # That is not cancellation of this delivery task. Nothing has been
            # uploaded yet, so retain the job for the replacement collector.
            if not asyncio.current_task().cancelling() and not send_started:
                log.warning('Delivery %s source read cancelled before send; retrying', job['id'])
                raise RetryBeforeSend(5) from None
            log.warning('Delivery %s cancelled; send_started=%s receipts=%s',
                        job['id'], send_started, len(known_ids))
            exc.destination_message_ids = tuple(known_ids)
            raise
        except RetryBeforeSend:
            if known_ids:
                raise DeliveryOutcomeUnknown(known_ids) from None
            raise
        except errors.FloodWaitError as exc:
            if known_ids:
                raise DeliveryOutcomeUnknown(known_ids) from exc
            # A user-account flood limit only affects sources read by that
            # account; delay this job without pausing the bot for everyone.
            raise RetryBeforeSend(exc.seconds) from exc
        except MediaUnavailable as exc:
            raise IncompleteFailure(str(exc)) from exc
        except (OSError,TimeoutError) as exc:
            if not send_started:
                raise RetryBeforeSend(30) from exc
            if known_ids:
                raise DeliveryOutcomeUnknown(known_ids) from exc
            raise
        except DeliveryOutcomeUnknown as exc:
            raise DeliveryOutcomeUnknown(list(dict.fromkeys(known_ids+list(exc.destination_message_ids)))) from None
        except Exception as exc:
            if known_ids:
                raise DeliveryOutcomeUnknown(known_ids) from exc
            raise
