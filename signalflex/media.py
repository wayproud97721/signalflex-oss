"""Retrieve permitted photo media into temporary storage."""
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import mimetypes
from telethon import TelegramClient, types

from signalflex.delivery import IncompleteFailure

class MediaUnavailable(Exception):
    pass


LEGACY_IMAGE_ERROR = 'No supported image; message was not sent without its media'


def media_issue(message):
    """Describe the actual Telegram type without exposing content or file names."""
    media = getattr(message, 'media', None)
    if media is None or isinstance(media, types.MessageMediaEmpty):
        return 'No attachment returned by Telegram. Check the original before retrying.'
    kind = type(media).__name__.removeprefix('MessageMedia')
    return f'Telegram media type {kind} is not supported. Nothing was sent.'


def other_snapshot(media):
    """Stable content identity without votes, voters or private answers."""
    if isinstance(media, types.MessageMediaDice) and not getattr(media, 'game_outcome', None):
        return f'Dice result: {media.emoticon} {media.value}'
    if isinstance(media, types.MessageMediaPoll) and not getattr(media, 'attached_media', None):
        poll = media.poll
        if any(getattr(a, 'media', None) for a in poll.answers):
            return None
        answers = [f'{i}. {a.text.text}' for i, a in enumerate(poll.answers, 1)]
        return '\n'.join(['Poll (snapshot)', poll.question.text, *answers])
    return None


def media_reference(message):
    """Persist identity, not a stale file_reference or the media bytes."""
    media = getattr(message, 'media', None)
    if media is None or isinstance(media, (types.MessageMediaWebPage, types.MessageMediaEmpty)):
        return None
    photo = getattr(message, 'photo', None)
    document = getattr(message, 'document', None)
    snapshot = other_snapshot(media)
    identity = str((photo or document).id) if photo or document else None
    extra = {}
    if snapshot:
        identity = hashlib.sha256(snapshot.encode()).hexdigest()
        extra['category'] = 'poll' if isinstance(media, types.MessageMediaPoll) else 'dice'
    return json.dumps({'kind':'photo' if photo else 'document' if document else 'unsupported',
        'id':identity, **extra,
        'grouped_id':str(message.grouped_id) if getattr(message,'grouped_id',None) else None,
        'restricted':bool(getattr(message,'noforwards',False))}, separators=(',',':'))


STICKER_TYPES = {'image/webp':'.webp','application/x-tgsticker':'.tgs','video/webm':'.webm'}


def sticker_kind(message):
    """File extension of a Telegram sticker (static, animated or video), else None."""
    document = getattr(message,'document',None)
    if document is None or getattr(message,'photo',None):
        return None
    if not any(isinstance(a, types.DocumentAttributeSticker) for a in (getattr(document,'attributes',None) or [])):
        return None
    return STICKER_TYPES.get(getattr(document,'mime_type',None))


def native_sticker(message, reference):
    """A sticker is sent as a sticker, never as an image file or a document."""
    if getattr(message,'noforwards',False):
        raise MediaUnavailable('Source restricts copying')
    if getattr(message,'grouped_id',None):
        raise MediaUnavailable('Album requires grouped delivery; not sent partially')
    kind = sticker_kind(message)
    if kind is None:
        raise MediaUnavailable('No supported sticker')
    if reference and reference.startswith('{'):
        expected = json.loads(reference)
        if expected.get('restricted'):
            raise MediaUnavailable('Source restricted copying at capture time')
        if expected.get('id') != str(message.document.id):
            raise MediaUnavailable('Source sticker changed after capture; review required')
    return kind


def native_image(message, reference, *, album=False):
    """Reuse Telegram's existing image object without decoding or re-encoding it."""
    if getattr(message,'noforwards',False):
        raise MediaUnavailable('Source restricts copying')
    if getattr(getattr(message,'media',None),'ttl_seconds',None):
        raise MediaUnavailable('Expiring media is not copied')
    if getattr(message,'grouped_id',None) and not album:
        raise MediaUnavailable('Album requires grouped delivery; not sent partially')
    photo = getattr(message,'photo',None)
    document = getattr(message,'document',None)
    if not photo and not (document and document.mime_type in ('image/jpeg','image/png','image/webp')):
        raise MediaUnavailable(media_issue(message))
    if reference and reference.startswith('{'):
        expected = json.loads(reference)
        if expected.get('restricted'):
            raise MediaUnavailable('Source restricted copying at capture time')
        if expected.get('grouped_id') and not album:
            raise MediaUnavailable('Album requires grouped delivery; not sent partially')
        if album and expected.get('grouped_id') != str(getattr(message,'grouped_id',None)):
            raise MediaUnavailable('Source album changed after capture')
        if expected['id'] != str((photo or document).id):
            raise MediaUnavailable('Source image changed after capture; review required')
    return message.media

def refreshed_media(row, members, fetched, album):
    '''Capture an identity change only for the same permitted source envelope.'''
    refreshed, changed = [], False
    for member, original in zip(members, fetched, strict=True):
        wanted = member['message_id'] if album else row['telegram_message_id']
        if (not original or getattr(original, 'id', None) != wanted or not getattr(original, 'peer_id', None)
                or getattr(original, 'noforwards', False) or getattr(getattr(original, 'media', None), 'ttl_seconds', None)):
            return None
        previous = member['reference'] if album else row['media_reference']
        current = media_reference(original)
        if not previous or not current or not previous.startswith('{'):
            return None
        before, after = json.loads(previous), json.loads(current)
        if (before.get('restricted') or before.get('grouped_id') != after['grouped_id']
                or bool(after['grouped_id']) != album or not after['id']):
            return None
        if any(before.get(k) != after.get(k) for k in ('kind', 'id')):
            changed = True
        edited = getattr(original, 'edit_date', None)
        if album and member.get('source_edited_at') and (not edited or edited.isoformat() < member['source_edited_at']):
            return None
        refreshed.append(dict(member, text=original.message or '',
                              entities_json=[e.to_dict() for e in (original.entities or [])], reference=current,
                              source_edited_at=edited.isoformat() if edited else None))
    if not changed:
        return None
    reference = json.dumps({'kind':'album', 'members': refreshed}, default=str) if album else refreshed[0]['reference']
    edits = [getattr(item, 'edit_date', None) for item in fetched]
    return (refreshed[0]['text'], json.dumps(refreshed[0]['entities_json'], default=str),
            reference, max(filter(None, edits), default=None))


def filtered_kind(message, reference, album):
    """Validate the captured identity before choosing an opt-in filter and Bot method."""
    if getattr(message, 'noforwards', False):
        raise MediaUnavailable('Source restricts copying')
    media = getattr(message, 'media', None)
    if getattr(media, 'ttl_seconds', None):
        raise MediaUnavailable('Expiring media is not copied')
    current = media_reference(message)
    if not reference and not current:
        return 'text', None
    if not current or not reference or not reference.startswith('{'):
        raise MediaUnavailable('Attachment changed after capture')
    expected = json.loads(reference)
    if expected.get('restricted'):
        raise MediaUnavailable('Source restricted copying at capture time')
    actual = json.loads(current)
    if any(expected.get(k) != actual.get(k) for k in ('id', 'kind', 'grouped_id')):
        raise MediaUnavailable('Source media changed after capture')
    if album != bool(actual['grouped_id']):
        raise MediaUnavailable('Album membership changed after capture')
    if actual['kind'] == 'photo':
        return 'photo', 'photo'
    if isinstance(media, types.MessageMediaPoll):
        return 'poll', None
    if actual['kind'] != 'document':
        return 'other', None
    doc = message.document
    mime = (getattr(doc, 'mime_type', None) or '').lower()
    attrs = getattr(doc, 'attributes', None) or []
    if any(isinstance(a, types.DocumentAttributeSticker) for a in attrs):
        return 'sticker', 'sticker'
    if mime == 'image/gif' or any(isinstance(a, types.DocumentAttributeAnimated) for a in attrs):
        return 'gif', 'animation'
    if mime.startswith('image/'):
        return 'photo', 'document'
    audio = next((a for a in attrs if isinstance(a, types.DocumentAttributeAudio)), None)
    if audio or mime.startswith('audio/'):
        return 'audio', 'voice' if getattr(audio, 'voice', False) else 'audio'
    if mime.startswith('video/') or any(isinstance(a, types.DocumentAttributeVideo) for a in attrs):
        return 'video', 'video'
    return 'document', 'document'


class _DirectProgress:
    """One file's size budget, scoped to a permitted Direct download."""

    def __init__(self, max_bytes, photo):
        self.photo = photo
        self.max_bytes = max_bytes
        self.expected = None

    def __call__(self, received, total):
        if received > self.max_bytes or (total or 0) > self.max_bytes:
            raise MediaUnavailable("Attachment exceeds size limit")


class CollectorClient(TelegramClient):
    async def download_file(self, input_location, file=None, **kwargs):
        # Let Telethon select the original rendition and handle DCs, retries
        # and CDN redirects. Its default 128 KiB chunks cost four round trips
        # for a 400 KiB photo. Use the supported 512 KiB request size only
        # for our bounded Direct photo path. Other callers keep the default.
        progress = kwargs.get('progress_callback')
        size = kwargs.get('file_size')
        if (isinstance(progress, _DirectProgress) and isinstance(input_location, types.InputPhotoFileLocation)
                and isinstance(size, int) and size > 0):
            progress(0, size)
            progress.expected = size
            # The fresh, permitted photo carries its own media DC. Passing
            # that hint avoids asking the home DC for a foreign file first.
            # Telethon still manages connection reuse and migration handling.
            photo = progress.photo
            if (isinstance(photo, types.Photo) and photo.id == input_location.id
                    and isinstance(photo.dc_id, int) and photo.dc_id > 0
                    and self.session.dc_id and photo.dc_id != self.session.dc_id
                    and kwargs.get('dc_id') is None):
                kwargs['dc_id'] = photo.dc_id
            if size >= 128 * 1024 and kwargs.get('part_size_kb') is None:
                kwargs['part_size_kb'] = 512
        return await super().download_file(input_location, file, **kwargs)


@asynccontextmanager
async def photo_file(client, message, *, max_bytes=20*1024*1024, sticker=False, document_upload=False):
    if getattr(message, "noforwards", False):
        raise MediaUnavailable("Source restricts copying")
    document = getattr(message,'document',None)
    extension = sticker_kind(message) if sticker else None
    if sticker and extension is None:
        raise MediaUnavailable("No supported sticker")
    if not sticker and not document_upload and not getattr(message, "photo", None) and not (document and document.mime_type in ('image/jpeg','image/png','image/webp')):
        raise MediaUnavailable("No supported image")
    with TemporaryDirectory(prefix="signalflex-") as directory:
        progress = _DirectProgress(max_bytes, getattr(message, "photo", None))
        target = directory + "/"
        if document_upload:
            if not document or (getattr(document, 'size', None) or 0) > max_bytes:
                raise MediaUnavailable("Attachment unavailable or over the size limit")
            # Do not let a sender-controlled file name choose the temporary path.
            suffix = mimetypes.guess_extension(getattr(document, 'mime_type', None) or '') or '.bin'
            target = str(Path(directory) / ('attachment' + suffix))
        result = await client.download_media(message, file=target, progress_callback=progress)
        if not result:
            raise MediaUnavailable("Photo download unavailable")
        path = Path(result).resolve()
        if not path.is_relative_to(Path(directory).resolve()) or not path.is_file():
            raise MediaUnavailable("Invalid media path")
        size = path.stat().st_size
        if not 0 < size <= max_bytes:
            raise MediaUnavailable("Invalid media size")
        if progress.expected is not None and size != progress.expected:
            raise MediaUnavailable("Photo size mismatch; not sent partially")
        if extension and path.suffix.lower() != extension:
            # The Bot API tells sticker formats apart by the file name.
            renamed = path.with_name('sticker' + extension)
            path.rename(renamed)
            path = renamed
        yield path
