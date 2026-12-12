"""Deterministic, opt-in presentation of source facts; no trade inference."""
import re
from datetime import timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext

from signalflex.ai_extract import number

BDT = timezone(timedelta(hours=6))
CLASSIFICATIONS = (
    'NEW BUY SIGNAL', 'NEW SELL SIGNAL', 'SIGNAL UPDATE', 'STOP LOSS UPDATE',
    'TAKE PROFIT UPDATE', 'BREAK EVEN UPDATE', 'SIGNAL CANCELLED', 'TRADE CLOSED',
    'GENERAL MESSAGE', 'UNVERIFIED SIGNAL', 'MARKET NEWS',
)
UPDATE_CLASSES = frozenset(CLASSIFICATIONS[2:8])
DIVIDER = '━━━━━━━━━━━━━━━━━━'


def update_facts(text):
    """Quote explicit results and instructions, never infer prices from pip counts."""
    facts = []
    for sentence in re.split(r'(?<!\d)\.|\.(?!\d)|[!\n;]', text or ''):
        if re.search(r"\?|\b(if|when|until|unless|before|after|might|would|could|will|may|should|expect|waiting|potential|not|never|no|avoid|don't|hasn't|isn't|didn't)\b", sentence, re.I):
            continue
        for hit in re.finditer(r'\b(?:TP|target|take profit)\s*(\d{1,2})\s+(?:hit|reached)\b', sentence, re.I):
            facts.append('TP' + hit[1] + ' hit')
        for pips in re.finditer(r'(?<![\d.,])([+-]\d+(?:\.\d+)?)\s*pips?\b', sentence, re.I):
            facts.append(pips[1] + ' pips')
        if re.search(r'\bmove\s+(?:your\s+)?(?:SL|stop loss)\s+to\s+entry\b(?!\s*[+-])', sentence, re.I):
            facts.append('Move SL to entry')
    return list(dict.fromkeys(facts))


def classification(item, *, source_text=None):
    """Preserve explicit update/general intent instead of inferring a new trade."""
    proposed, kind = item.get('classification'), item.get('kind')
    if kind == 'news':
        return 'MARKET NEWS'
    text = ' '.join((source_text or '').upper().split())
    has_setup = (kind == 'signal' and item.get('direction') in ('BUY', 'SELL')
                 and (item.get('entry_prices') or (item.get('entry_zone_low') and item.get('entry_zone_high')))
                 and (item.get('stop_loss') or item.get('take_profits')))
    if not has_setup and re.search(r'\b(?:WAITING(?: FOR CONFIRMATION)?|REJECTION NEEDED|CANDLE IS TOO BIG FOR MAKING ENTRY)\b', text):
        return 'GENERAL MESSAGE'
    # Result/update wording takes precedence over a model accidentally calling it new.
    patterns = (
        ('BREAK EVEN UPDATE', r'\bSL\s+CTC\b'),
        ('SIGNAL UPDATE', r'^(?:ENTERED|RESULT(?:\s+(?:XAUUSD|XAGUSD)(?:\s+.*)?)?)$|\bBOOKING\s+\d+%?\s+PROFIT\b'),
        ('SIGNAL CANCELLED', r'\b(?:SIGNAL|ORDER|TRADE)?\s*CANCEL(?:LED|ED)?\b'),
        ('TRADE CLOSED', r'\b(?:TRADE\s+CLOSED|CLOSE(?:D)?\s+(?:TRADE|POSITION|NOW|ALL)|EXIT(?:ED)?\s+(?:TRADE|POSITION))\b'),
        ('BREAK EVEN UPDATE', r'\b(?:BREAK[ -]?EVEN|MOVE\s+(?:SL|STOP LOSS)\s+TO\s+(?:ENTRY|BE))\b'),
        ('STOP LOSS UPDATE', r'\b(?:(?:MOVE|UPDATE|TRAIL|NEW)\s+(?:SL|STOP LOSS)|(?:SL|STOP LOSS)\s+(?:HIT|UPDATE(?:D)?|MOVED))\b'),
        ('TAKE PROFIT UPDATE', r'\b(?:(?:TP|TAKE PROFIT|TARGET)\s*\d*\s*(?:HIT|REACHED|UPDATE(?:D)?)|(?:UPDATE|MOVE)\s+(?:TP|TAKE PROFIT|TARGET))\b'),
        ('SIGNAL UPDATE', r'\b(?:UPDATE|RUNNING IN PROFIT|BOOK(?:ED)? PROFIT|PARTIAL(?:LY)? CLOSED)\b'),
    )
    for label, pattern in patterns:
        if text and re.search(pattern, text):
            return label
    if 'Move SL to entry' in update_facts(text):
        return 'BREAK EVEN UPDATE'
    if proposed == 'UNVERIFIED SIGNAL':
        return proposed
    if kind in ('other', 'analysis'):
        return 'GENERAL MESSAGE'
    if proposed in UPDATE_CLASSES:
        return proposed
    if kind == 'update':
        return 'SIGNAL UPDATE'
    if proposed == 'GENERAL MESSAGE' and not has_setup:
        return proposed
    direction = item.get('direction')
    if kind == 'signal' and direction in ('BUY', 'SELL'):
        expected = f'NEW {direction} SIGNAL'
        if proposed in ('NEW BUY SIGNAL', 'NEW SELL SIGNAL') and proposed != expected:
            return 'UNVERIFIED SIGNAL'
        return expected
    return 'UNVERIFIED SIGNAL' if kind == 'signal' else 'GENERAL MESSAGE'


def classify(item, issues=(), *, source_text=None):
    result = classification(item, source_text=source_text)
    return 'UNVERIFIED SIGNAL' if issues and result in ('NEW BUY SIGNAL', 'NEW SELL SIGNAL') else result


def level_issues(item):
    """Never repair inconsistent direction, zone stops or target order."""
    direction = item.get('direction')
    if classification(item) in UPDATE_CLASSES:
        return []
    if direction not in ('BUY', 'SELL'):
        return []
    low, high = number(item.get('entry_zone_low')), number(item.get('entry_zone_high'))
    entry = number(item.get('entry_price'))
    entries = [number(v) for v in item.get('entry_prices') or []]
    bounds = [v for v in (low, high, entry, *entries) if v is not None]
    stop = number(item.get('stop_loss'))
    targets = [number(v) for v in item.get('take_profits') or []]
    issues = []
    if bounds:
        bottom, top = min(bounds), max(bounds)
        if stop is not None and ((direction == 'BUY' and stop >= bottom) or (direction == 'SELL' and stop <= top)):
            issues.append(f'Stop loss is not outside the entry zone for a {direction}.')
        if any(v is not None and ((direction == 'BUY' and v <= top) or (direction == 'SELL' and v >= bottom)) for v in targets):
            issues.append(f'Take profit is on the wrong side of the entry for a {direction}.')
    valid = [v for v in targets if v is not None]
    if any((direction == 'BUY' and b < a) or (direction == 'SELL' and b > a) for a, b in zip(valid, valid[1:])):
        issues.append('Take profit order contradicts the stated direction.')
    return issues


def risk_reward(item, issues=()):
    """R:R for each supplied target; entry-zone midpoint is stated explicitly."""
    if issues or level_issues(item) or set(item.get('uncertain_fields') or []) & {
            'direction', 'entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss', 'take_profits'}:
        return 'UNVERIFIED'
    low, high = number(item.get('entry_zone_low')), number(item.get('entry_zone_high'))
    if (low is None) != (high is None):
        return 'NOT PROVIDED'
    direction = item.get('direction')
    stop = number(item.get('stop_loss'))
    targets = [number(v) for v in item.get('take_profits') or []]
    with localcontext() as context:
        context.prec = 64
        entry = (low + high) / Decimal(2) if low is not None else number(item.get('entry_price'))
        if entry is None or stop is None or not targets:
            return 'NOT PROVIDED'
        if direction not in ('BUY', 'SELL') or any(t is None for t in targets):
            return 'UNVERIFIED'
        risk = entry - stop if direction == 'BUY' else stop - entry
        if risk <= 0:
            return 'UNVERIFIED'
        parts = []
        for index, target in enumerate(targets, 1):
            reward = target - entry if direction == 'BUY' else entry - target
            if reward <= 0:
                return 'UNVERIFIED'
            ratio = (reward / risk).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            parts.append(f'TP{index} 1:{ratio}')
        basis = f'entry-zone midpoint {format(entry, "f")}' if low is not None else 'provided entry'
        return '; '.join(parts) + f' ({basis})'


def numbered(values, positions):
    # A missing price must not shift the source's later labels.
    if (not isinstance(positions, list) or len(positions) != len(values)
            or not all(type(i) is int and i > 0 for i in positions)):
        return enumerate(values, 1)
    return zip(positions, values)


def entry_lines(item):
    entries = item.get('entry_prices') or []
    if entries:
        return [f'📍 Entry {i}: {price}' for i, price in numbered(entries, item.get('entry_numbers'))]
    if item.get('entry_price'):
        i, price = next(numbered([item['entry_price']], item.get('entry_numbers')))
        return [f'📍 Entry {i}: {price}' if i != 1 else f'📍 Entry: {price}']
    return []


def render(item, issues, source, posted_at, *, delivery=False, source_text=None, image=False):
    """Compact Telegram post for delivery. Preserve the original verbose review API."""
    if delivery:
        from signalflex.ai_analysis import compose
        return compose(item, issues, source, posted_at, source_text=source_text, image=image, delivery=True)

    checks = list(dict.fromkeys([*issues, *level_issues(item)]))
    unclear = set(item.get('uncertain_fields') or [])
    if unclear and not any(c.startswith('Unclear:') for c in checks):
        checks.append('Unclear: ' + ', '.join(sorted(unclear)) + '.')
    category = classify(item, checks)
    unverified = bool(checks) or category == 'UNVERIFIED SIGNAL'
    def field(name):
        value = item.get(name)
        if value in (None, ''):
            return 'UNVERIFIED' if name in unclear else 'NOT PROVIDED'
        return str(value) + (' (UNVERIFIED)' if name in unclear else '')

    lines = [DIVIDER, '🤖 SIGNALFLEX AI ANALYSIS', DIVIDER, '']
    analysis = ' '.join(str(item.get('analysis') or '').split())
    if checks:
        # Keep detailed checks in the review record, not in the Telegram message.
        analysis = ''
    if analysis:
        lines.extend(['AI Analysis: ' + analysis, ''])
    lines.extend([category, ''])
    if category in UPDATE_CLASSES:
        # Updates are not fresh entry instructions. Show only supplied facts.
        context = [str(item[key]) for key in ('symbol', 'direction') if item.get(key)]
        if context:
            lines.append('Previous signal: ' + ' — '.join(context))
        if item.get('entry_zone_low') is not None or item.get('entry_zone_high') is not None:
            lines.append('Entry reference: ' + field('entry_zone_low') + ' – ' + field('entry_zone_high'))
        elif item.get('entry_price') is not None:
            lines.append('Entry reference: ' + field('entry_price'))
        if item.get('stop_loss') is not None:
            lines.append('🛑 Stop Loss: ' + field('stop_loss'))
        for index, target in numbered(item.get('take_profits') or [], item.get('take_profit_numbers')):
            lines.append(f'🎯 TP{index}: {target}' + (' (UNVERIFIED)' if 'take_profits' in unclear else ''))
        if not analysis:
            lines.append('Update received. See the original message for details.')
    elif category != 'GENERAL MESSAGE':
        direction = item.get('direction') if item.get('direction') in ('BUY', 'SELL') else 'UNVERIFIED'
        icon = '🟢' if direction == 'BUY' else '🔴' if direction == 'SELL' else '⚠️'
        lines.extend([f'{icon} {field("symbol")} — {direction}',
            'Order Type: ' + (str(item['order_type']).upper() if item.get('order_type') else 'UNVERIFIED' if 'order_type' in unclear else 'NOT PROVIDED'), ''])
        if item.get('entry_zone_low') is not None or item.get('entry_zone_high') is not None:
            entry = field('entry_zone_low') + ' – ' + field('entry_zone_high')
        else:
            entry = field('entry_price')
        lines.extend(entry_lines(item) if item.get('entry_prices') else [f'📍 Entry: {entry}'])
        lines.extend(['', f'🛑 Stop Loss: {field("stop_loss")}', ''])
        targets = item.get('take_profits') or []
        lines.extend([f'🎯 TP{i}: {target}' + (' (UNVERIFIED)' if 'take_profits' in unclear else '')
            for i, target in numbered(targets, item.get('take_profit_numbers'))] or ['🎯 Take Profit: ' + ('UNVERIFIED' if 'take_profits' in unclear else 'NOT PROVIDED')])
        lines.extend(['', '📊 Risk Reward: ' + risk_reward(item, checks)])
    if item.get('timeframe'):
        lines.append('Timeframe: ' + field('timeframe'))
    visual_review = any(c.startswith('Image-only prices') for c in checks)
    zones_unclear = visual_review or any(f == 'zones' or f.startswith(('zones.', 'zones[')) for f in unclear)
    levels_unclear = visual_review or any(f == 'key_levels' or f.startswith(('key_levels.', 'key_levels[')) for f in unclear)
    for zone in ([] if zones_unclear else item.get('zones') or []):
        lines.append('📍 ' + str(zone.get('label') or 'Zone') + ': ' + str(zone.get('low') or 'NOT PROVIDED')
            + (' – ' + str(zone['high']) if zone.get('high') is not None else ''))
    if item.get('key_levels') and not levels_unclear:
        lines.append('Levels: ' + ', '.join(str(v) for v in item['key_levels']))
    if unverified:
        omitted = (bool(item.get('zones')) and zones_unclear) or (bool(item.get('key_levels')) and levels_unclear)
        reason = 'Unclear chart prices omitted; check the original.' if omitted else 'Check the original text and image before using these values.'
        lines.append('🔎 Validation: UNVERIFIED — ' + reason)
    else:
        lines.append('🔎 Validation: CONSISTENT WITH PROVIDED INPUT')
    lines.extend(['', DIVIDER, '📡 From Source: ' + str(source or 'NOT PROVIDED')])
    if posted_at is not None and posted_at.tzinfo is not None:
        local = posted_at.astimezone(BDT)
        lines.extend(['📅 Posted: ' + local.strftime('%d %b %Y'), '🕒 Time: ' + local.strftime('%H:%M:%S') + ' BDT'])
    else:
        lines.extend(['📅 Posted: NOT PROVIDED', '🕒 Time: NOT PROVIDED BDT'])
    return '\n'.join(lines)
