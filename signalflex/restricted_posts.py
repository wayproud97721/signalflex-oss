"""Restricted-source eligibility. Never persist a member's identity or chat in counters."""
import asyncio
import logging
from contextlib import contextmanager
import re
from time import monotonic

from telethon import types, utils

from signalflex import ai_connections, ai_extract
from signalflex.ai_provider import ProviderError, ProviderUnavailable

ADMIN_TTL = 600
CHAT = re.compile(
    r"\b(?:should i|can i|could i|shall i|what do you think|anyone|my (?:tp|sl|trade)|lol|lmao)\b"
    r"|(?:আমি কি|আমার (?:এসএল|স্টপ|SL)|কিনব কি|কিনবো কি|বেচবো কি|নিব কি|নেব কি|নিবো কি|হাহা)", re.I)
GREETING = re.compile(
    r"^(?:sticker|hi|hey|hello|thanks?|thank you|good (?:morning|night|afternoon|evening)|gm|ok|nice|"
    r"শুভ সকাল|শুভ রাত্রি|সুপ্রভাত|ধন্যবাদ|সালাম|আসসালামু আলাইকুম|ভালো আছেন)"
    r"(?:\s+(?:all|everyone|traders|team|bro|ভাই|সবাইকে))?[\W_]*$", re.I)


def free_openrouter(row):
    model = (row.get('model') or '').strip().lower()
    return (row.get('provider') == 'openrouter'
            and (model.endswith(':free') or model == 'openrouter/free')
            and (not row.get('base_url') or row['base_url'].rstrip('/') == 'https://openrouter.ai/api/v1'))


class FreeRouter(ai_connections.GatewayProvider):
    """No fallback to a metered connection, including during a pause or retry."""

    async def eligible(self):
        usable, configured = await ai_connections.chain(self.pool, free_only=False, connection_id=self.connection_id)
        return [r for r in usable if free_openrouter(r)], [r for r in configured if free_openrouter(r)]

    async def generate_json(self, model, prompt, schema, image=None, mime=None, purpose=None):
        usable, _ = await self.eligible()
        errors = []
        for i, row in enumerate(usable):
            try:
                data, info = await ai_connections.attempt_once(self.pool, row, prompt, schema, image, mime,
                    purpose=purpose or self.purpose, fallback=i > 0, provider_factory=self.provider_factory,
                    timeout=ai_connections.FAST_FALLBACK_SECONDS if i + 1 < len(usable) else None)
            except ProviderError as exc:
                errors.append((row, exc))
                continue
            self.last_info = info
            return data, info
        if errors:
            raise ai_connections.combined(errors)
        raise ProviderUnavailable('No free OpenRouter model is currently available.')


def restricted(job):
    return (job.get('origin') == 'restricted_source' or job.get('source_id') is not None
            or bool(job.get('source_message_ids')) or job.get('telegram_message_id') is not None)


def reproduces_input(job, text):
    """An attribution line or whitespace changes do not make a copy an analysis."""
    if not restricted(job):
        return False
    raw = ' '.join((job.get('input_text') or '').casefold().split())
    if not raw:
        return False
    body = ' '.join((text or '').split('📡 ', 1)[0].casefold().split())
    whole = ' '.join((text or '').casefold().split())
    # A short tag like "SL hit" or "BUY" can legitimately occur in a summary.
    return raw in (body, whole) or (len(raw.split()) >= 5 and raw in whole)


async def trusted_sender(client, peer, message, *, broadcast=False):
    # A user posting as some other channel is not an anonymous admin of this group.
    sender = getattr(message, 'from_id', None)
    if isinstance(sender, (types.PeerChannel, types.PeerChat)):
        return utils.get_peer_id(sender) == peer
    if broadcast or getattr(message, 'post', False):
        return True
    user_id = getattr(sender, 'user_id', None) or getattr(message, 'sender_id', None)
    if not isinstance(user_id, int) or user_id <= 0:
        return False
    # Scope the cache to this client, not just the peer. Disconnecting a
    # collector drops its cache and never transfers authority to a new login.
    cache = getattr(client, '_sf_admin_cache', None)
    if cache is None:
        cache = {}
        client._sf_admin_cache = cache
    expires, admins = cache.get(peer, (0, set()))
    if monotonic() >= expires:
        try:
            async with asyncio.timeout(8):
                participants = await client.get_participants(peer, filter=types.ChannelParticipantsAdmins())
            admins = set()
            for user in participants:
                role = getattr(user, 'participant', None)
                # Basic chats may return everyone despite a filter.
                if isinstance(role, (types.ChannelParticipantAdmin, types.ChannelParticipantCreator,
                                     types.ChatParticipantAdmin, types.ChatParticipantCreator)):
                    admins.add(user.id)
            cache[peer] = monotonic() + ADMIN_TTL, admins
        except Exception:
            cache[peer] = monotonic() + 30, set()
            return False
    return user_id in admins


def drop_reason(text, trusted, has_image):
    if trusted or has_image:
        return None
    words = ' '.join((text or '').split())
    if not words or not any(c.isalnum() for c in words):
        return 'member_media'
    if GREETING.fullmatch(words):
        return 'member_chat'
    if CHAT.search(words) or '?' in words or '？' in words:
        if not ai_extract.rule_parse(words)[1]:
            return 'member_chat'
    # Ambiguous messages, including non-English trading instructions, are
    # classified from the actual source. A keyword alone cannot admit them.
    return None


async def remember_drop(conn, source_id, message_id, reason):
    await conn.execute("""INSERT INTO ai_source_drops(source_id,telegram_message_id,reason)
        VALUES($1,$2,$3) ON CONFLICT DO NOTHING""", source_id, message_id, reason)


async def reject_chat(pool, job, item, issues):
    """Discard the transient input as part of the rejection, before any send."""
    if not restricted(job) or job.get('sender_trusted'):
        return False
    if item['kind'] != 'other':
        return False
    async with pool.acquire() as conn, conn.transaction():
        if job.get('source_id') and job.get('telegram_message_id'):
            await remember_drop(conn, job['source_id'], job['telegram_message_id'], 'classified_chat')
        await conn.execute("""UPDATE ai_jobs SET status='rejected',input_text=NULL,image=NULL,image_mime=NULL,
            image_sha256=NULL,extraction=NULL,output_text=NULL,signal_data=NULL,issues='[]',
            last_error='Member chat excluded',processing_completed_at=now(),updated_at=now()
            WHERE id=$1 AND status='processing'""", job['id'])
    return True


@contextmanager
def measure(phase):
    start = monotonic()
    try:
        yield
    finally:
        logging.getLogger('uvicorn.error.signalflex.ai').info(
            'Restricted AI %s_ms=%d', phase, round((monotonic() - start) * 1000))


async def annotate(conn, job_id, trusted, post):
    from signalflex.transport import source_reply_id
    parent = next((value for m in post if (value := source_reply_id(m))), None)
    await conn.execute('UPDATE ai_jobs SET sender_trusted=$2,source_reply_id=$3 WHERE id=$1',
                       job_id, trusted, parent)


async def watch_health(pool):
    """A silent channel is healthy when history reads keep succeeding."""
    await asyncio.sleep(120)
    while True:
        try:
            from signalflex.ai_engine import ai_settings
            if (await ai_settings(pool))['enabled'] and await pool.fetchval(
                    "SELECT value FROM app_settings WHERE key='external_effects_suspended'") != 'true':
                await check_heartbeats(pool)
        except Exception as error:
            logging.getLogger(__name__).warning('Restricted heartbeat check failed: %s', type(error).__name__)
        await asyncio.sleep(60)


async def check_heartbeats(pool):
    await pool.execute("""WITH stalled AS (
            SELECT s.id::text AS source_id FROM sources s
            LEFT JOIN ai_source_checkpoints c ON c.source_id=s.id
            WHERE s.ai_analysis AND s.copying_restricted AND s.archived_at IS NULL
            AND coalesce(c.last_polled_at, c.updated_at, '-infinity'::timestamptz) < now()-interval '2 minutes'
        ), resolved AS (
            UPDATE alerts SET resolved_at=now() WHERE kind='ai_source_stalled' AND resolved_at IS NULL
            AND NOT EXISTS (SELECT FROM stalled WHERE source_id=alerts.details->>'source_id')
        )
        INSERT INTO alerts(kind,details)
        SELECT 'ai_source_stalled',jsonb_build_object('source_id',source_id) FROM stalled
        WHERE NOT EXISTS (SELECT FROM alerts WHERE kind='ai_source_stalled' AND resolved_at IS NULL
            AND details->>'source_id'=stalled.source_id)""")
