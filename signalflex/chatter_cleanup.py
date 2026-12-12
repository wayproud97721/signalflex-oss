"""Remove non-signal chatter from the destination group after a delay.

Regular forwarding copies every source post exactly. Signals and anything
trading-related (BUY/SELL, TP/SL hits, chart images, prices) stay forever;
greetings, lone stickers, chit-chat and promos are deleted from Telegram by the
bot after `chatter_cleanup_minutes` (policy; 0 turns it off). The database
history is not touched. Telegram lets a bot delete its own messages for 48
hours, so older deliveries are only marked as kept.
"""
import asyncio
import json
import logging
import re

log = logging.getLogger('signalflex.cleanup')
INTERVAL_SECONDS = 60
DEFAULT_MINUTES = 60
DELETE_WINDOW_HOURS = 46
TRADING = re.compile(r'''\b(buy|sell|long|short|tp\s*\d*|sl|stop|stoploss|target|targets|entry|enter|limit|take\s*profit|
    pips?|hit|hits|closed?|close\s+now|running|profit|loss|breakeven|break\s*even|be|tp\d|xau\w*|gold|silver|oil|btc\w*|eth\w*|
    us30|nas\w*|spx|dxy|[a-z]{3}(usd|jpy|eur|gbp|chf|cad|aud|nzd)|signal|signals|zone|support|resistance|chart|setup|
    trade|trades|update|scalp|swing|bullish|bearish|cancel+ed|cancel|activated|triggered|secure|partial)\b''', re.I | re.X)
PRICE = re.compile(r'\d{3,}(?:[.,]\d+)?|\d+\.\d{2,}')


def is_signal_related(text, media_reference):
    """True keeps the post. Photos (charts) are always kept; text is kept when it
    has a trading word or a price-like number. Lone stickers/files and chatter are not."""
    try:
        media = json.loads(media_reference) if media_reference else None
    except (ValueError, TypeError):
        media = None
    if media and media.get('kind') == 'photo':
        return True
    text = text or ''
    return bool(TRADING.search(text) or PRICE.search(text))


async def cleanup_minutes(pool):
    from signalflex.settings import operational_settings
    value = (await operational_settings(pool))['policy'].get('chatter_cleanup_minutes', DEFAULT_MINUTES)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_MINUTES


async def cleanup_once(pool, sender_factory=None, *, limit=100):
    """One pass. Returns how many Telegram messages were deleted."""
    minutes = await cleanup_minutes(pool)
    if minutes <= 0:
        return 0
    # Too old for the bot to delete, sent by a user account (legacy) or without a
    # receipt: never guessed at, only marked as kept so they are not scanned again.
    await pool.execute(f"""UPDATE deliveries SET cleanup_status='kept' WHERE cleanup_status IS NULL
        AND status='delivered' AND (delivered_at<now()-interval '{DELETE_WINDOW_HOURS} hours'
            OR sender_type<>'bot' OR cardinality(destination_message_ids)=0)""")
    rows = await pool.fetch("""SELECT d.id,d.destination_peer_id,d.destination_message_ids,d.destination_message_id,
            d.sender_type,m.text,m.media_reference FROM deliveries d JOIN messages m ON m.id=d.message_id
        WHERE d.cleanup_status IS NULL AND d.status='delivered' AND d.sender_type='bot'
          AND d.delivered_at<now()-$1::int*interval '1 minute' ORDER BY d.delivered_at LIMIT $2""", minutes, limit)
    if not rows:
        return 0
    keep = [r['id'] for r in rows if is_signal_related(r['text'], r['media_reference'])]
    if keep:
        await pool.execute("UPDATE deliveries SET cleanup_status='kept' WHERE id=ANY($1::bigint[])", keep)
    chatter = [r for r in rows if r['id'] not in set(keep)]
    if not chatter:
        return 0
    from signalflex.bot_delivery import verified_bot
    sender = await (sender_factory() if sender_factory else verified_bot(pool))
    deleted = 0
    for row in chatter:
        ids = [int(i) for i in row['destination_message_ids']]
        status = 'deleted'
        try:
            await sender.request('deleteMessages', {'chat_id': row['destination_peer_id'], 'message_ids': ids})
            deleted += len(ids)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning('Chatter cleanup failed: %s', type(error).__name__)
            status = 'failed'
        await pool.execute('UPDATE deliveries SET cleanup_status=$2 WHERE id=$1', row['id'], status)
    return deleted


async def run_chatter_cleanup(pool, *, first_delay=60, interval=INTERVAL_SECONDS):
    await asyncio.sleep(first_delay)
    while True:
        try:
            if await pool.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'") != 'true':
                await cleanup_once(pool)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # cleanup must never stop forwarding
            log.warning('Chatter cleanup pass failed: %s', type(error).__name__)
        await asyncio.sleep(interval)
