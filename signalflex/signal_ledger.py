"""Typed, 30-day delivery facts. No message bodies, media, or model prose."""
import asyncio
import json
import logging
import re
from decimal import Decimal

from signalflex import ai_extract, signal_format

log = logging.getLogger(__name__)
LOCK = 78241029
DIRECT = """
    SELECT 'direct' AS origin,d.id AS receipt_id,m.source_id,s.title AS source_title,
        m.telegram_message_id,m.source_reply_id,d.destination_peer_id,d.destination_thread_id,
        d.delivered_at,m.text,m.media_reference,NULL::jsonb AS signal_data,
        NULL::jsonb AS extraction,NULL::jsonb AS issues,NULL::bigint[] AS source_message_ids
    FROM deliveries d JOIN messages m ON m.id=d.message_id JOIN sources s ON s.id=m.source_id
    WHERE d.status='delivered' AND d.routing_id IS NULL AND d.delivered_at >= now()-interval '30 days'
        AND cardinality(d.destination_message_ids)>0
        AND d.destination_peer_id::text=(SELECT value FROM app_settings WHERE key='destination')
        AND d.destination_thread_id IS NOT DISTINCT FROM
            (SELECT value::bigint FROM app_settings WHERE key='destination_thread_id')
        AND NOT EXISTS (SELECT 1 FROM signal_ledger WHERE origin='direct' AND receipt_id=d.id)
"""
AI = """
    SELECT 'ai' AS origin,j.id AS receipt_id,j.source_id,j.source_label AS source_title,
        j.telegram_message_id,j.source_reply_id,j.destination_peer_id,j.destination_thread_id,
        j.delivered_at,j.input_text AS text,NULL AS media_reference,
        j.signal_data,j.extraction,j.issues,j.source_message_ids
    FROM ai_jobs j
    WHERE j.status='delivered' AND j.origin='restricted_source' AND j.source_id IS NOT NULL
        AND j.telegram_message_id IS NOT NULL AND j.destination_peer_id IS NOT NULL
        AND j.delivered_at >= now()-interval '30 days' AND cardinality(j.destination_message_ids)>0
        AND j.destination_peer_id::text=(SELECT value FROM app_settings WHERE key='destination')
        AND j.destination_thread_id IS NOT DISTINCT FROM
            (SELECT value::bigint FROM app_settings WHERE key='destination_thread_id')
        AND NOT EXISTS (SELECT 1 FROM signal_ledger WHERE origin='ai' AND receipt_id=j.id)
"""


def unpack(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def facts_input(row):
    ids = row['source_message_ids'] or [row['telegram_message_id']]
    media = unpack(row['media_reference'])
    if isinstance(media, dict) and media.get('kind') == 'album' and media.get('members'):
        members = media['members']
        return [m['message_id'] for m in members], '\n'.join(m.get('text') or '' for m in members)
    return ids, row['text'] or ''


def checked_ai(row):
    data = unpack(row['signal_data'])
    if data:
        if data.get('validation_status') != 'VALIDATED':
            return {}
        low, high = data.get('entry_minimum'), data.get('entry_maximum')
        return dict(data, entry_price=low if low == high else None,
                    entry_zone_low=low if high != low else None,
                    entry_zone_high=high if high != low else None)
    # The original restricted route stores the checks separately.
    return {} if unpack(row['issues']) != [] else unpack(row['extraction']) or {}


# A target number is always positive. Zero encodes the explicit statement
# "all targets" until the renderer knows the linked signal's target count.
ALL_TARGETS = 0
_TARGET = r'\b(?:tp|target|take profit)\s*#?([1-9১-৯][0-9০-৯]?)\b'
_SUCCESS = r'(?:(?:hit|reached|done|smashed|হিট)\b|[✅✔✓])'
_STOP = r'(?:sl|stop[ -]?loss|এসএল)'
_UNCERTAIN = re.compile(
    r"\?|\b(if|when|unless|until|after|before|would|could|may|will|might|"
    r"should|expected?|waiting|potential|almost|not|no|never|avoid|\w+n't)\b|যদি|হয়নি|হয়নি")
_CHECKED_TARGET = re.compile(r'(\b(?:tp|target|take profit)\s*#?\d{1,2})[ \t]*[✅✔✓]\ufe0f?', re.I)


def signal_text(text):
    """A check next to the label of a new target is decoration, not evidence.
    Remove a standalone checked label, never parse its ordinal as its price."""
    def replace(match):
        return match[1] if re.match(r'[ \t]*[:=@\-]?[ \t]*\d', text[match.end():]) else ''
    return _CHECKED_TARGET.sub(replace, text)


def events_in(text):
    """Only affirmative facts. A discussion, target price or instruction to
    close a trade is not proof that it has been closed."""
    if ai_extract.rule_parse(signal_text(text))[1]:
        return [], [], None
    events, targets, pips = [], [], set()
    for sentence in re.split(r'(?<!\d)\.|\.(?!\d)|[!\n;।]', text.casefold().replace('’', "'")):
        if _UNCERTAIN.search(sentence):
            continue
        if re.search(r'\ball\s+(?:targets?|tps?|take profits?)\s+(?:were\s+)?' + _SUCCESS, sentence):
            events.append('tp')
            targets.append(ALL_TARGETS)
        # The suffix in "TP1 & TP2 hit" confirms both explicitly named targets.
        # "TP2 hit" on its own says nothing about TP1.
        for match in re.finditer(_TARGET + r'(?:\s*(?:&|and|,)\s*' + _TARGET +
                                 r')*\s*(?:was\s+|were\s+)?' + _SUCCESS, sentence):
            events.append('tp')
            targets.extend(int(n) for n in re.findall(_TARGET, match[0]))
        for match in re.finditer(r'\bhit\s+' + _TARGET + r'(?!\s+(?:next|soon)\b)', sentence):
            events.append('tp')
            targets.append(int(match[1]))
        if re.search(r'\b(?:tp|target|take profit)\s+(?:was\s+)?(?:hit|reached)\b', sentence):
            events.append('tp')
        if re.search(r'\b(?:' + _STOP + r'\s*(?:was\s+)?(?:(?:hit|হিট)\b|❌)|hit\s+' +
                     _STOP + r'\b|stopped out\b)', sentence):
            events.append('sl')
        if re.search(r'\b(?:break[ -]?even|(?:move|moved) (?:your )?(?:sl|stop loss) to (?:entry|be)|sl ctc)\b', sentence):
            events.append('be')
        if re.search(r'\b(?:trade|position|order)\s+(?:is |was )?closed\b|\bclosed (?:the )?(?:trade|position)\b', sentence):
            events.append('closed')
        if re.search(r'\b(?:signal|order|trade)\s+(?:is |was )?cancel(?:led|ed)\b|^cancel(?:led|ed)\b', sentence.strip()):
            events.append('cancelled')
        for match in re.finditer(r'(?<![\d.,])([+-]\d{1,8}(?:\.\d{1,8})?)\s*pips?\b', sentence):
            pips.add(Decimal(match[1]))
    if len(pips) == 1:
        events.append('pips')
    return list(dict.fromkeys(events)), sorted(set(targets)), next(iter(pips)) if len(pips) == 1 else None


def price(value):
    return str(value) if len(str(value)) <= 32 and ai_extract.number(value) is not None else None


def facts(row):
    ids, text = facts_input(row)
    direct = row['origin'] == 'direct'
    if direct:
        item, complete = ai_extract.rule_parse(signal_text(text))
    else:
        item = checked_ai(row)
        complete = item.get('kind') == 'signal' or item.get('classification') in ('NEW BUY SIGNAL', 'NEW SELL SIGNAL')
    symbol = ai_extract.canonical_symbol(item.get('symbol'))
    if not re.fullmatch(r'[A-Z0-9]{2,16}', symbol or ''):
        symbol = None
    values = dict(origin=row['origin'], receipt_id=row['receipt_id'], source_id=row['source_id'],
                  source_title=' '.join(row['source_title'].split())[:200], source_message_ids=ids,
                  source_reply_id=row['source_reply_id'], destination_peer_id=row['destination_peer_id'],
                  destination_thread_id=row['destination_thread_id'], delivered_at=row['delivered_at'],
                  kind='other', status='other', symbol=symbol)
    category = signal_format.classification(item, source_text=text)
    events, targets, pips = events_in(text)
    if not events and category in signal_format.UPDATE_CLASSES and (
            _UNCERTAIN.search(text.casefold()) or re.search(r'\b(?:tp|target)\s*\d{3,}\s+hit\b', text, re.I)):
        return values
    if not complete and (events or category in signal_format.UPDATE_CLASSES) and (direct or item.get('kind') == 'update' or
            item.get('classification') in signal_format.UPDATE_CLASSES):
        values.update(kind='update', status='unlinked', events=events or ['update'], tp_hits=targets, pips=pips)
    elif complete and symbol and item.get('direction') in ('BUY','SELL') and not (
            direct and ai_extract.verify(item, source_text=text)):
        entry = price(item.get('entry_price'))
        low, high = price(item.get('entry_zone_low')), price(item.get('entry_zone_high'))
        entries = [price(v) for v in item.get('entry_prices') or []]
        if any(v is None for v in entries):
            return values
        if entry or entries or (low and high):
            targets = [(i, price(v)) for i, v in signal_format.numbered(
                item.get('take_profits') or [], item.get('take_profit_numbers')) if price(v)]
            values.update(kind='signal', status='open', side=item['direction'], entry_price=entry,
                          zone_low=low, zone_high=high, stop_loss=price(item.get('stop_loss')),
                          entry_prices=entries, entry_numbers=item.get('entry_numbers') or [],
                          take_profits=[v for _, v in targets], take_profit_numbers=[i for i, _ in targets])
    return values


async def match_signal(conn, fact):
    # Do not silently replace an explicit but unresolved reply with a guess.
    if not fact['symbol'] and not fact['source_reply_id']:
        return None
    matches = await conn.fetch("""
        SELECT id FROM signal_ledger WHERE kind='signal' AND source_id=$1
          AND destination_peer_id=$2 AND destination_thread_id IS NOT DISTINCT FROM $3
          AND delivered_at <= $4 AND ($5::varchar IS NULL OR symbol=$5)
          AND (($6::bigint IS NOT NULL AND $6=ANY(source_message_ids))
               OR ($6 IS NULL AND status='open'))
        LIMIT 2""", fact['source_id'], fact['destination_peer_id'], fact['destination_thread_id'],
        fact['delivered_at'], fact['symbol'], fact['source_reply_id'])
    return matches[0]['id'] if len(matches) == 1 else None


async def insert_fact(conn, row):
    fact = facts(row)
    if fact['kind'] == 'signal':
        # A source edit is another receipt, not another trade.
        duplicate = await conn.fetchval("""SELECT id FROM signal_ledger
            WHERE kind='signal' AND source_id=$1 AND destination_peer_id=$2
              AND destination_thread_id IS NOT DISTINCT FROM $3 AND source_message_ids && $4::bigint[] LIMIT 1""",
            fact['source_id'], fact['destination_peer_id'], fact['destination_thread_id'], fact['source_message_ids'])
        if duplicate:
            fact.update(kind='other', status='other')
    if fact['kind'] == 'update':
        fact['signal_id'] = await match_signal(conn, fact)
        if fact['signal_id']:
            fact['status'] = 'linked'
    created = await conn.fetchval("""INSERT INTO signal_ledger (
        origin, receipt_id, source_id, source_title, source_message_ids, source_reply_id,
        destination_peer_id, destination_thread_id, delivered_at, kind, status, symbol, side,
        entry_price, zone_low, zone_high, stop_loss, take_profits, events, tp_hits, pips, signal_id,
        entry_prices, entry_numbers, take_profit_numbers)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,$23,$24,$25)
        ON CONFLICT (origin,receipt_id) DO NOTHING RETURNING id""",
        fact['origin'], fact['receipt_id'], fact['source_id'], fact['source_title'], fact['source_message_ids'],
        fact['source_reply_id'], fact['destination_peer_id'], fact['destination_thread_id'], fact['delivered_at'],
        fact['kind'], fact['status'], fact['symbol'], fact.get('side'), fact.get('entry_price'), fact.get('zone_low'),
        fact.get('zone_high'), fact.get('stop_loss'), fact.get('take_profits', []), fact.get('events', []),
        fact.get('tp_hits', []), fact.get('pips'), fact.get('signal_id'),
        fact.get('entry_prices', []), fact.get('entry_numbers', []), fact.get('take_profit_numbers', []))
    if created and fact.get('signal_id'):
        status = 'closed' if set(fact['events']) & {'closed','cancelled','sl'} else 'updated'
        await conn.execute("UPDATE signal_ledger SET status=$2 WHERE id=$1 AND status <> 'closed'",
                           fact['signal_id'], status)
    return created


async def record_receipt(pool, origin, receipt_id):
    """Only after durable success. Failure never resends an already sent post."""
    try:
        async with asyncio.timeout(1), pool.acquire() as conn, conn.transaction():
            await conn.execute('SELECT pg_advisory_xact_lock($1::bigint)', LOCK)
            sql = DIRECT + ' AND d.id=$1' if origin == 'direct' else AI + ' AND j.id=$1'
            row = await conn.fetchrow(sql, receipt_id)
            if row:
                await insert_fact(conn, row)
    except Exception as exc:
        log.warning('Ledger receipt deferred to backfill (%s)', type(exc).__name__)


async def backfill(conn):
    """Caller owns the transaction. Do not swallow errors before raw cleanup."""
    await conn.execute('SELECT pg_advisory_xact_lock($1::bigint)', LOCK)
    query = DIRECT + ' UNION ALL ' + AI + ' ORDER BY delivered_at, origin, receipt_id'
    count = 0
    async for row in conn.cursor(query, prefetch=100):
        if await insert_fact(conn, row):
            count += 1
    return count
