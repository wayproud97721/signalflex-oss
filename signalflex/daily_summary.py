"""Main-group daily report from delivered facts, independent of model availability."""
import asyncio
import logging
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone

from signalflex import ai_engine, signal_ledger
from signalflex.bot_delivery import verified_bot
from signalflex.signal_format import BDT, numbered

log = logging.getLogger(__name__)
CUTOFF = time(23, 59)
CATCH_UP_END = time(2)
DAY = timedelta(days=1)
SETTING = 'daily_summary_enabled'


def due_date(now):
    local = now.astimezone(BDT)
    if local.time() >= CUTOFF:
        return local.date()
    if local.time() < CATCH_UP_END:
        return local.date() - DAY
    return None


def bounds(day):
    end = datetime.combine(day, CUTOFF, BDT)
    return end - DAY, end


def outcome(update):
    labels = {'sl': 'SL হিট', 'be': 'ব্রেক ইভেন', 'closed': 'বন্ধ', 'cancelled': 'বাতিল'}
    results = []
    for event in update['events']:
        if event == 'tp':
            names = ('সব TP' if signal_ledger.ALL_TARGETS in update['tp_hits'] else
                     ', '.join('TP' + str(n) for n in update['tp_hits']) or 'TP')
            results.append(names + ' হিট')
        elif event == 'pips' and update['pips'] is not None:
            results.append(f"{update['pips']:+f} পিপস")
        elif event in labels:
            results.append(labels[event])
    return ', '.join(results) or 'আপডেট এসেছে'


def progress(targets, stop, changes, numbers=None):
    """Only mark targets explicitly reported. Missing evidence is a dash, never a loss."""
    hits = {n for row in changes if 'tp' in row['events'] for n in row['tp_hits']}
    planned = {i for i, _ in numbered(targets or [], numbers)}
    if signal_ledger.ALL_TARGETS in hits and planned:
        hits |= planned
        hits.remove(signal_ledger.ALL_TARGETS)
    labels = [' '.join(f"TP{n} {'✓' if n in hits else '–'}" for n in sorted(planned))] if planned else []
    for row in changes:
        # Retain unnumbered hits and out-of-plan numbers without guessing.
        missing = [n for n in row['tp_hits'] if n not in planned and
                   not (n == signal_ledger.ALL_TARGETS and planned)]
        events = [e for e in row['events'] if e not in ('update', 'tp', 'sl')]
        if 'tp' in row['events'] and (missing or not row['tp_hits']):
            events.insert(0, 'tp')
        if 'sl' in row['events']:
            labels.append('SL হিট' + (' ' + stop if stop else ''))
        if events:
            labels.append(outcome(dict(events=events, tp_hits=missing, pips=row['pips'])))
    if not changes:
        labels.append('খোলা (আপডেট নেই)')
    elif not hits and all(row['events'] == ['update'] for row in changes):
        labels.append('আপডেট এসেছে')
    return ' · '.join(dict.fromkeys(labels))


def render(day, rows):
    """Rows are cutoff-bounded. Never consult a later status for an earlier day."""
    signals = [r for r in rows if r['kind'] == 'signal']
    by_source, updates = defaultdict(list), defaultdict(list)
    for s in signals:
        by_source[s['source_id']].append(s)
    for r in rows:
        if r['kind'] == 'update':
            updates[r['signal_id']].append(r)
    stamp = day.strftime('%d-%m-%Y')
    if not signals and not updates:
        return [f'{stamp} · আজ কোনো সিগন্যাল আসেনি।']
    buys = sum(s['side'] == 'BUY' for s in signals)
    lines = [f'{stamp} · মোট {len(signals)} সিগন্যাল · বাই {buys} · সেল {len(signals)-buys}']
    tp = sl = opened = 0
    for group in by_source.values():
        lines.append(f"{group[0]['source_title']} · {len(group)}")
        for s in group:
            changes = updates.pop(s['id'], [])
            tp += any('tp' in r['events'] for r in changes)
            sl += any('sl' in r['events'] for r in changes)
            opened += not changes
            result = progress(s['take_profits'], s['stop_loss'], changes, s.get('take_profit_numbers'))
            entries = s.get('entry_prices') or ([s['entry_price']] if s['entry_price'] else [])
            if entries and (len(entries) > 1 or (s.get('entry_numbers') or [1])[0] > 1):
                zone = ' · '.join(f'E{i} {value}' for i, value in numbered(entries, s.get('entry_numbers')))
            else:
                zone = s['entry_price'] or f"{s['zone_low']}–{s['zone_high']}"
            lines.append(f"{s['symbol']} {s['side']} {zone} · {result}")
    for linked_id, changes in updates.items():
        if linked_id:
            change = changes[0]
            result = progress(change.get('linked_targets'), change.get('linked_stop'), changes,
                              change.get('linked_numbers'))
            symbol = change.get('linked_symbol') or change['symbol'] or ''
            lines.append(f"আগের সিগন্যাল · {change['source_title']} {symbol} · {result}")
        else:
            for change in changes:
                lines.append(f"সংযোগ অনিশ্চিত · {change['source_title']} {change['symbol'] or ''} · {outcome(change)}")
    lines.append(f'আজকের সিগন্যালের ফল · TP হিট {tp} · SL হিট {sl} · খোলা {opened}')
    return split_lines(lines)


def split_lines(lines, limit=4000):
    """Preserve complete lines when possible and bound UTF-16 length."""
    parts, current = [], ''
    for line in lines:
        candidate = current + '\n' + line if current else line
        if len(candidate.encode('utf-16-le')) <= 2 * limit:
            current = candidate
            continue
        if current:
            parts.append(current)
        while len(line.encode('utf-16-le')) > 2 * limit:
            parts.append(line[:limit // 2])
            line = line[limit // 2:]
        current = line
    if current:
        parts.append(current)
    return parts


async def preview(conn, day, peer, thread):
    start, end = bounds(day)
    rows = await conn.fetch("""SELECT f.*,s.symbol AS linked_symbol,
            s.take_profits AS linked_targets,s.take_profit_numbers AS linked_numbers,
            s.stop_loss AS linked_stop FROM signal_ledger f
        LEFT JOIN signal_ledger s ON s.id=f.signal_id
        WHERE f.delivered_at > $1 AND f.delivered_at <= $2 AND f.kind IN ('signal','update')
          AND f.destination_peer_id=$3 AND f.destination_thread_id IS NOT DISTINCT FROM $4
        ORDER BY f.delivered_at,f.id""", start, end, peer, thread)
    return render(day, rows)


async def enabled(conn):
    value = await conn.fetchval('SELECT value FROM app_settings WHERE key=$1', SETTING)
    return value is None or value == 'true'


async def allowed(pool, can_claim):
    return (await enabled(pool)
            and await pool.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'") != 'true'
            and await can_claim())


async def send_due(pool, can_claim, *, clock=lambda: datetime.now(timezone.utc)):
    """One durable date claim. Never retry a part whose acceptance is ambiguous."""
    day = due_date(clock())
    if not day or await pool.fetchval('SELECT 1 FROM daily_summary_runs WHERE report_date=$1', day):
        return False
    if not await allowed(pool, can_claim):
        return False
    target = await ai_engine.destination(pool)
    if not target:
        return False
    bot, peer, thread = target
    if peer >= 0 or await pool.fetchval('SELECT 1 FROM destination_routes WHERE peer_id=$1', peer):
        return False
    sender = await verified_bot(pool)
    if sender.expected_id != bot['id']:
        return False
    async with pool.acquire() as conn, conn.transaction():
        await signal_ledger.backfill(conn)
        parts = await preview(conn, day, peer, thread)
        if due_date(clock()) != day or not await enabled(conn):
            return False
        claimed = await conn.fetchval("""INSERT INTO daily_summary_runs(
            report_date,destination_peer_id,destination_thread_id,status,part_count)
            VALUES ($1,$2,$3,'sending',$4) ON CONFLICT DO NOTHING RETURNING report_date""",
            day, peer, thread, len(parts))
    if not claimed:
        return False
    try:
        for index, part in enumerate(parts):
            if (not await allowed(pool, can_claim) or await ai_engine.destination(pool) != target
                    or due_date(clock()) != day):
                raise RuntimeError('Summary send guard changed')
            result = await sender.send_message(peer, part, formatting_entities=[], message_thread_id=thread)
            if type(result.id) is not int or result.id <= 0:
                raise ValueError('Missing summary receipt')
            await pool.execute("""UPDATE daily_summary_runs
                SET destination_message_ids=array_append(destination_message_ids,$2::bigint),
                    status=CASE WHEN part_count=$3 THEN 'delivered' ELSE 'sending' END,
                    completed_at=CASE WHEN part_count=$3 THEN now() END
                WHERE report_date=$1""", day, result.id, index + 1)
    except (Exception, asyncio.CancelledError):
        await pool.execute("""UPDATE daily_summary_runs SET status='uncertain'
            WHERE report_date=$1 AND status='sending'""", day)
        raise
    return True


async def run_daily_summary(pool, can_claim):
    initialized = False
    while True:
        try:
            if not initialized:
                async with pool.acquire() as conn, conn.transaction():
                    await signal_ledger.backfill(conn)
                initialized = True
            await send_due(pool, can_claim)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning('Daily summary check failed (%s)', type(exc).__name__)
        await asyncio.sleep(15)
