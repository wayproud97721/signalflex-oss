"""Replica extraction rules: a non-AI parser, the AI prompt/schema and verification.

The AI is a transcriber, not an analyst. Every price it returns must be found
verbatim in the authorized input (the text, or the text visible in the image),
and anything it cannot read for certain is held for owner review. Nothing here
ever fills in, rounds or "corrects" a trading value.
"""
import ast
import re
from decimal import Decimal, InvalidOperation

SPECIAL_SYMBOLS = ('GOLD', 'SILVER', 'US30', 'NAS100', 'US100', 'SPX500', 'US500', 'GER40', 'GER30', 'UK100',
    'USOIL', 'UKOIL', 'WTI', 'BRENT', 'XAUUSD', 'XAGUSD', 'DXY', 'JPN225', 'HK50')
QUOTES = 'USDT|USDC|USD|EUR|GBP|JPY|CHF|AUD|CAD|NZD|BTC|ETH'
SYMBOL_RE = re.compile(r'(?<![A-Z0-9])(' + '|'.join(SPECIAL_SYMBOLS) + r'|[A-Z]{2,6}/?(?:' + QUOTES + r'))(?![A-Z0-9])')
DIRECTION_RE = re.compile(r'(?<![A-Z])(BUY|SELL|LONG|SHORT)(?![A-Z])')
# Keep price matches on the same line as their labels. A nearby axis tick
# or a price labelled "current" is not evidence for an absent entry.
_VALUE = r'(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3},\d{4,8}|\d{1,16}(?:\.\d{1,16})?)(?![\dA-Z]|\.\d)'
_PRICE = re.compile(_VALUE)
_LABEL = re.compile(
    r'(?<![A-Z0-9])(?:(?P<ordinal>\d{1,2})(?:ST|ND|RD|TH)[ \t]+)?'
    r'(?:(?P<entry>ENTRY|ENTRIES|ENTER|E(?=\d))|'
    r'(?P<stop>SL|S/L|STOP[ \t]*LOSS)|(?P<tp>TPS?|T/P|TAKE[ \t]*PROFITS?|TARGETS?))'
    r'(?![A-Z])')
_DIRECT = re.compile(
    r'(?<![A-Z])(?:BUY|SELL|LONG|SHORT)(?![A-Z])'
    r'(?:[ \t]+(?:LIMIT|STOP(?![ \t]*LOSS)|NOW|MARKET|AT|ZONE|AREA|'
    + SYMBOL_RE.pattern + r')){0,4}')
_SEPARATOR = re.compile(r'[ \t]*(?:(?:AT\b|[:=@\-–—→])+[ \t]*)?')
_LIST = re.compile(r'[ \t]*(?:[,/|&+]|\bAND\b)[ \t]*')
_RANGE = re.compile(r'[ \t]*(?:[-–—~]|\bTO\b|/)[ \t]*')
_INDEX = re.compile(r'[ \t]*(?:[#(][ \t]*)?(\d{1,2})(?!\d|[.,]\d)(?:\)|\.)?')
_PAIRED = re.compile(r'[ \t]*/[ \t]*#?(\d{1,2})(?=[ \t]*[:=@])')
_DIGITS = str.maketrans('০১২৩৪৫৬৭৮৯', '0123456789')
_BANGLA = {
    'গোল্ড': 'GOLD', 'সোনা': 'GOLD', 'সিলভার': 'SILVER',
    'বাই': 'BUY', 'কিনুন': 'BUY', 'সেল': 'SELL', 'বিক্রি': 'SELL',
    'লিমিট': 'LIMIT', 'এন্ট্রি': 'ENTRY', 'এন্ট্রী': 'ENTRY', 'প্রবেশ': 'ENTRY',
    'জোন': 'ZONE', 'থেকে': 'TO', 'এসএল': 'SL', 'এস এল': 'SL',
    'স্টপ লস': 'SL', 'স্টপলস': 'SL', 'টিপি': 'TP', 'টি পি': 'TP',
    'টার্গেট': 'TP', 'টেক প্রফিট': 'TP', 'প্রথম': '1ST', 'দ্বিতীয়': '2ND',
    '১ম': '1ST', '২য়': '2ND', 'ওপেন': 'OPEN',
}
_WORD = re.compile(r'(?<![ঀ-৿])(?:' + '|'.join(map(re.escape, _BANGLA)) + r')(?![ঀ-৥])')

PRICE_FIELDS = ('entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss')
LIST_FIELDS = ('entry_prices', 'take_profits', 'support_levels', 'resistance_levels')


def number(value):
    """Exact numeric value of a written price, or None. '2,350.50' and '2350.5'
    are the same value; a lone comma is read as a decimal separator."""
    if value is None:
        return None
    text = str(value).strip().replace(' ', '')
    if ',' in text and '.' in text:
        text = text.replace(',', '')
    elif text.count(',') == 1 and len(text.split(',')[1]) != 3:
        text = text.replace(',', '.')
    else:
        text = text.replace(',', '')
    if not re.fullmatch(r'\d+(?:\.\d+)?', text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _normalize(text):
    upper = _WORD.sub(lambda m: _BANGLA[m[0]], (text or '').upper()).translate(_DIGITS)
    return re.sub(r'[📍🎯🛑🔴🟢💰➡️👉✅✔★*\x60⚡🔹]', ' ', upper).replace('：', ':')


def numbers_in(text):
    """Do not let an entry/target index serve as independent price evidence."""
    written = _normalize(text)
    pieces = []
    cursor = 0
    for match in _LABEL.finditer(written):
        ordinal, end = _index(written, match)
        if ordinal and (pair := _PAIRED.match(written, end)):
            end = pair.end()
        pieces.append(written[cursor:match.start()])
        cursor = end
    pieces.append(written[cursor:])
    return {n for n in (number(m[0]) for m in _PRICE.finditer(' '.join(pieces))) if n is not None}


def empty_signal():
    return {'is_trading_signal': False, 'symbol': None, 'direction': None, 'order_type': None,
        'entry_price': None, 'entry_prices': [], 'entry_zone_low': None, 'entry_zone_high': None, 'stop_loss': None,
        'take_profits': [], 'support_levels': [], 'resistance_levels': [], 'timeframe': None,
        'visible_text': '', 'chart_present': False, 'chart_description': '', 'uncertain_fields': [], 'notes': ''}


def canonical_symbol(value):
    symbol = (value or '').upper().replace('/', '').replace(' ', '')
    return {'GOLD': 'XAUUSD', 'SILVER': 'XAGUSD'}.get(symbol, symbol or None)


def interval(text):
    match = re.search(r'\b([MHDW])\s*([1-9]\d{0,2})\b|\b([1-9]\d{0,2})\s*(MIN(?:UTE)?S?|M|HOURS?|H|DAYS?|D|WEEKS?|W)\b', text or '', re.I)
    if match:
        unit, count, reverse, suffix = match.groups()
        return (unit or suffix)[0].upper() + (count or reverse)


def chart_interval(signal):
    value = signal['timeframe']
    explicit = interval(value)
    if explicit:
        return explicit
    if signal['chart_present']:
        if value in {'1', '3', '5', '15', '30', '45'}:
            return 'M' + value
        header = signal['visible_text'].splitlines()[:3]
        ticker = re.escape(signal['symbol'] or 'UNKNOWN')
        for line in header:
            match = re.search(rf'(?:\b(?:{ticker}|GOLD|SILVER)\b\s*[,·|]|\btimeframe\s*:|·)\s*(1|3|5|15|30|45)(?=\s*[·|,]|\s*$)', line, re.I)
            if match:
                return 'M' + match[1]
            if interval(line):
                return interval(line)
    return value if value and not value.isdigit() else None


def _index(text, match):
    """Consume the ordinal separately, even for TP3: OPEN."""
    start = match.end()
    if match['ordinal']:
        return int(match['ordinal']), start
    index = _INDEX.match(text, start)
    if not index or match['stop']:
        return None, start
    # TP 25 can itself be a price, but TP25, TP 2 and TP 25: ... are labels.
    if (len(index[1]) == 1 or not index[0][0].isspace() or '#' in index[0] or ')' in index[0]
            or re.match(r'[ \t]*(?:[:=@]|\d|OPEN\b|HIT\b|DONE\b)', text[index.end():])):
        return int(index[1]), index.end()
    return None, start


def _values(text, start, *, entry=False, multiple=False):
    """Read one contiguous labelled field, retaining exact price strings."""
    first = _PRICE.match(text, _SEPARATOR.match(text, start).end())
    if not first:
        return [], None
    if entry and not multiple:
        separator = _RANGE.match(text, first.end())
        if separator and (second := _PRICE.match(text, separator.end())):
            return [], tuple(sorted((first[0], second[0]), key=number))
    values = [first[0]]
    cursor = first.end()
    while separator := _LIST.match(text, cursor):
        following = _PRICE.match(text, separator.end())
        if not following:
            break
        values.append(following[0])
        cursor = following.end()
    return values, None


_MARK = re.compile(r'(?<!\w)(SUPPORT|RESISTANCE|DEMAND|SUPPLY|ORDER BLOCK|FVG|KEY LEVELS?|'
                   r'সাপোর্ট|রেজিস্ট্যান্স|ডিমান্ড|সাপ্লাই)(?:[ \t]+(?:ZONE|AREA))?(?!\w)')
_QUOTE = re.compile(r'(?<!\w)(?:CURRENT(?: PRICE)?|CMP|LAST PRICE|AXIS)(?!\w)')


def annotations(text):
    """Literal secondary areas and current quotes are separate from trade roles."""
    text = _normalize(text)
    marks, quotes = {}, set()
    for match in _QUOTE.finditer(text):
        value = _PRICE.match(text, _SEPARATOR.match(text, match.end()).end())
        if value:
            quotes.add(number(value[0]))
    for match in _MARK.finditer(text):
        label = match[1]
        values, bounds = _values(text, match.end(), entry=not label.startswith('KEY'))
        if bounds:
            marks[(label, *map(number, bounds))] = bounds
        for value in values:
            marks[label, number(value), None] = (value, None)
    return marks, quotes


def _levels(text, signal):
    entries, targets, zones, stops = {}, {}, set(), set()
    next_entry = next_target = 1
    conflicts = {}
    for match in _LABEL.finditer(text):
        index, start = _index(text, match)
        entry = bool(match['entry'])
        paired = None
        if index is not None:
            # "Entry 1/2: 4240 / 4245" labels two independent orders.
            paired = _PAIRED.match(text, start)
            if paired:
                start = paired.end()
        elif entry:
            qualifier = re.match(r'[ \t]+(?:ZONE|PRICE|POINT|AREA)\b', text[start:])
            if qualifier:
                start += qualifier.end()
        values, zone = _values(text, start, entry=entry, multiple=bool(paired))
        if match['stop']:
            stops.update(values)
            continue
        if zone:
            zones.add(zone)
            continue
        slots, name = (entries, 'entry_prices') if entry else (targets, 'take_profits')
        n = index or (next_entry if entry else next_target)
        for i, value in enumerate(values):
            if paired and i == 1:
                n = int(paired[1])
            if n in slots and number(slots[n]) != number(value):
                conflicts.setdefault(name, set()).add(n)
            else:
                slots[n] = value
            n += 1
        if not values and re.match(r'[ \t]*[:=-]?[ \t]*OPEN\b', text[start:]):
            n += 1
        if entry:
            next_entry = max(n, next_entry)
        else:
            next_target = max(n, next_target)

    for match in _DIRECT.finditer(text):
        values, zone = _values(text, match.end(), entry=True)
        if zone:
            zones.add(zone)
        elif values and not entries:
            entries = dict(enumerate(values, 1))
    if len(zones) == 1:
        signal['entry_zone_low'], signal['entry_zone_high'] = next(iter(zones))
    elif zones:
        signal['uncertain_fields'].append('entry_zone_low')
    if len(stops) == 1:
        signal['stop_loss'] = next(iter(stops))
    elif stops:
        signal['uncertain_fields'].append('stop_loss')
    if conflicts:
        signal['conflicting_levels'] = {name: sorted(indices) for name, indices in conflicts.items()}
        signal['uncertain_fields'].extend(conflicts)
        for name, indices in conflicts.items():
            slots = entries if name == 'entry_prices' else targets
            for idx in indices:
                del slots[idx]
    signal['entry_numbers'] = sorted(entries)
    if len(entries) == 1:
        signal['entry_price'] = next(iter(entries.values()))
    else:
        signal['entry_prices'] = [entries[n] for n in sorted(entries)]
    signal['take_profit_numbers'] = sorted(targets)
    signal['take_profits'] = [targets[n] for n in sorted(targets)]


def rule_parse(text):
    """Deterministic parser for plain-text signals. Returns a signal dict and
    whether it found the minimum set (symbol, direction, entry, SL or TP)."""
    signal = empty_signal()
    upper = _normalize(text)
    signal['timeframe'] = interval(upper)
    signal['visible_text'] = text or ''
    symbols = list(dict.fromkeys(canonical_symbol(m) for m in SYMBOL_RE.findall(upper)))
    directions = list(dict.fromkeys('BUY' if d in ('BUY', 'LONG') else 'SELL' for d in DIRECTION_RE.findall(upper)))
    if len(symbols) == 1:
        signal['symbol'] = symbols[0]
    elif symbols:
        signal['uncertain_fields'].append('symbol')
    if len(directions) == 1:
        signal['direction'] = directions[0]
    elif directions:
        signal['uncertain_fields'].append('direction')
    if re.search(r'(?<![A-Z])LIMIT(?![A-Z])', upper):
        signal['order_type'] = 'limit'
    elif re.search(r'(?<![A-Z])(?:NOW|MARKET|CMP)(?![A-Z])', upper):
        signal['order_type'] = 'market'
    elif re.search(r'(?<![A-Z])(?:BUY|SELL)\s+STOP(?!\s*LOSS)', upper):
        signal['order_type'] = 'stop'
    _levels(upper, signal)
    has_entry = bool(signal['entry_price'] or signal['entry_prices'] or signal['entry_zone_low'])
    complete = bool(signal['symbol'] and signal['direction'] and has_entry
        and (signal['stop_loss'] or signal['take_profits']) and not signal['uncertain_fields'])
    signal['is_trading_signal'] = complete
    return signal, complete


SCHEMA = {'type': 'OBJECT', 'properties': {
    'is_trading_signal': {'type': 'BOOLEAN'},
    'symbol': {'type': 'STRING', 'nullable': True},
    'direction': {'type': 'STRING', 'enum': ['BUY', 'SELL'], 'nullable': True},
    'order_type': {'type': 'STRING', 'enum': ['market', 'limit', 'stop'], 'nullable': True},
    'entry_price': {'type': 'STRING', 'nullable': True},
    'entry_prices': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
    'entry_zone_low': {'type': 'STRING', 'nullable': True},
    'entry_zone_high': {'type': 'STRING', 'nullable': True},
    'stop_loss': {'type': 'STRING', 'nullable': True},
    'take_profits': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
    'support_levels': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
    'resistance_levels': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
    'timeframe': {'type': 'STRING', 'nullable': True},
    'visible_text': {'type': 'STRING'},
    'chart_present': {'type': 'BOOLEAN'},
    'chart_description': {'type': 'STRING'},
    'uncertain_fields': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
    'notes': {'type': 'STRING'}},
    'required': ['is_trading_signal', 'symbol', 'direction', 'entry_price', 'stop_loss', 'take_profits',
        'visible_text', 'chart_present', 'timeframe', 'uncertain_fields']}

PROMPT = """You are a high-fidelity transcription engine for a trading-signal relay. You are NOT a trading analyst.
Read the authorized input below (text and/or image) and copy the trading signal exactly as written.

Strict rules:
- Copy every price exactly as it is written in the input, as a string, with the same digits and decimals. Never round, convert, complete or estimate a number.
- Only report a value if it is clearly written or labelled in the input. If a value is missing, write null (or an empty list). Never infer stop loss, take profit, entry or levels from the chart shape, candles, indicators or your own opinion.
- For multiple entries put each price in entry_prices, never the list number. Do not turn them into a zone.
- direction is BUY or SELL only when the input states it (buy/long = BUY, sell/short = SELL).
- support_levels / resistance_levels only when the input labels them as support/resistance (or S/R).
- visible_text: transcribe the signal text and every price with its label, verbatim, including price tags on a chart
  (at most 800 characters). Skip the plain axis scale and unrelated text.
- timeframe: read the chart header interval beside the ticker (15 means M15), or explicit text like H1 or 15 min chart. Never infer it from prices or axes. Use null if unclear.
- chart_description: a short factual description of what the chart visibly shows (timeframe label, drawn lines and their labels). No predictions.
- If any field is blurry, cut off, ambiguous or you are not fully certain, list that field name in uncertain_fields.
- is_trading_signal is false if the input is not a trading signal.
"""


def ai_prompt(text):
    prompt = PROMPT
    if text:
        prompt += '\nAuthorized text / caption supplied with this input (verbatim):\n<<<\n' + text + '\n>>>\n'
    return prompt


PRICE_KEYS = ('price', 'value', 'level', 'low')
PRICE_TEXT = re.compile(r'\d[\d,]*(?:\.\d+)?')


def price_value(v):
    """One price as text. Some models (Claude through OpenAI-compatible gateways) answer a list of
    strings with objects like {"label": ..., "price": ...}; take the price out instead of printing the object."""
    if isinstance(v, dict):
        v = next((v[k] for k in PRICE_KEYS if v.get(k) not in (None, '')), None)
    if v in (None, '') or isinstance(v, (list, dict, bool)):
        return None
    text = str(v).strip()
    if text.startswith('{'):
        try:
            parsed = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            parsed = None
        if isinstance(parsed, dict):
            return price_value(parsed)
    if any(c in text for c in '{}[]') or "'price'" in text or '"price"' in text:
        found = PRICE_TEXT.findall(text.split('price', 1)[-1])
        text = found[0] if found else ''
    return text[:40] if any(c.isdigit() for c in text) else None


def clean(raw):
    """Keep only known fields with the expected types; never coerce numbers."""
    signal = empty_signal()
    for key in signal:
        value = raw.get(key, signal[key])
        if isinstance(signal[key], list):
            if not isinstance(value, list):
                signal[key] = []
            elif key in LIST_FIELDS:
                signal[key] = list(dict.fromkeys(p for p in map(price_value, value) if p))[:12]
            else:
                signal[key] = [str(v).strip()[:40] for v in value if str(v).strip()][:12]
        elif isinstance(signal[key], bool):
            signal[key] = value is True
        elif key in ('visible_text', 'chart_description', 'notes'):
            signal[key] = str(value or '')[:6000]
        elif key in PRICE_FIELDS:
            signal[key] = price_value(value)
        else:
            signal[key] = str(value).strip()[:40] if value not in (None, '') else None
    if signal['direction'] not in (None, 'BUY', 'SELL'):
        signal['direction'], signal['uncertain_fields'] = None, signal['uncertain_fields'] + ['direction']
    if signal['symbol']:
        signal['symbol'] = canonical_symbol(signal['symbol'])
    signal['timeframe'] = chart_interval(signal)
    return signal


def prices(signal):
    values = [(f, signal.get(f)) for f in PRICE_FIELDS if signal.get(f)]
    for f in LIST_FIELDS:
        values += [(f, v) for v in signal.get(f) or []]
    return values


def comparable(signal):
    return {'symbol': signal.get('symbol'), 'direction': signal.get('direction'),
        **{f: number(signal.get(f)) for f in PRICE_FIELDS},
        **{f: [number(v) for v in signal.get(f) or []] for f in LIST_FIELDS}}


def verify(signal, *, source_text=None, check=None, rule=None, image=False):
    """Return a list of human-readable issues. An empty list means every value
    was found in the authorized input and all independent readings agree."""
    if not image:
        from signalflex import signal_format
        if signal_format.classification({}, source_text=source_text) in signal_format.UPDATE_CLASSES:
            return ['Trade update, not a new signal']
        if not signal.get('is_trading_signal') and not rule:
            return ['Not a trading signal']
    if image and check is not None:
        # Only corroborated optional overlays may reach the review or chart.
        check = dict(check)
        for key in ('support_levels', 'resistance_levels'):
            agreed = {number(v) for v in check.get(key, [])}
            shared = [v for v in signal.get(key, []) if number(v) in agreed]
            if comparable(signal)[key] != comparable(check)[key]:
                signal['uncertain_fields'] = [v for v in signal.get('uncertain_fields', []) if v != key]
            signal[key] = check[key] = shared
    issues = []
    if not signal.get('is_trading_signal'):
        issues.append('This does not look like a complete trading signal.')
    for field, label in (('symbol', 'symbol'), ('direction', 'Buy/Sell direction')):
        if not signal.get(field):
            issues.append(f'The {label} could not be read.')
    if not (signal.get('entry_price') or signal.get('entry_prices') or signal.get('entry_zone_low')):
        issues.append('No entry price or entry zone could be read.')
    if not (signal.get('stop_loss') or signal.get('take_profits')):
        issues.append('No stop loss or take profit could be read.')
    if signal.get('uncertain_fields'):
        issues.append('Unclear fields: ' + ', '.join(sorted(set(signal['uncertain_fields']))) + '.')
    written = numbers_in(source_text) if source_text else set()
    if image:
        written |= numbers_in(signal.get('visible_text'))
    for field, value in prices(signal):
        parsed = number(value)
        if parsed is None:
            issues.append(f'{field} "{value}" is not a plain price.')
        elif parsed not in written:
            issues.append(f'{field} {value} was not found in the input, so it is not trusted.')
    if check is not None and comparable(check) != comparable(signal):
        differing = [k for k, v in comparable(signal).items() if comparable(check)[k] != v]
        issues.append('Two independent AI readings disagree on: ' + ', '.join(differing) + '.')
    if rule is not None:
        mine, theirs = comparable(signal), comparable(rule)
        differing = [k for k in ('symbol', 'direction', 'entry_price', 'entry_prices', 'entry_zone_low', 'entry_zone_high', 'stop_loss', 'take_profits')
            if theirs[k] not in (None, []) and mine[k] != theirs[k]]
        if differing:
            issues.append('The AI and the rule parser disagree on: ' + ', '.join(differing) + '.')
    issues += consistency(signal)
    return issues


def consistency(signal):
    """Flag (never fix) levels that contradict the stated direction."""
    direction = signal.get('direction')
    entries = [number(signal.get(f)) for f in ('entry_price', 'entry_zone_low', 'entry_zone_high')]
    entries.extend(map(number, signal.get('entry_prices') or []))
    entries = [e for e in entries if e is not None]
    if not direction or not entries:
        return []
    low, high = min(entries), max(entries)
    stop = number(signal.get('stop_loss'))
    targets = [t for t in (number(v) for v in signal.get('take_profits') or []) if t is not None]
    issues = []
    if direction == 'BUY':
        if stop is not None and stop >= low:
            issues.append('Stop loss is not below the entry for a BUY. Check the source.')
        if any(t <= high for t in targets):
            issues.append('A take profit is not above the entry for a BUY. Check the source.')
    else:
        if stop is not None and stop <= high:
            issues.append('Stop loss is not above the entry for a SELL. Check the source.')
        if any(t >= low for t in targets):
            issues.append('A take profit is not below the entry for a SELL. Check the source.')
    return issues


def summary(signal):
    """Plain structured text built only from extracted values."""
    lines = [f"{'🟢' if signal.get('direction') == 'BUY' else '🔴'} {signal.get('direction') or '?'} {signal.get('symbol') or '?'}"
        + (f" ({signal['order_type']})" if signal.get('order_type') else '')]
    if signal.get('timeframe'):
        lines.append(f"Timeframe: {signal['timeframe']}")
    if signal.get('entry_zone_low') and signal.get('entry_zone_high'):
        lines.append(f"Entry zone: {signal['entry_zone_low']} – {signal['entry_zone_high']}")
    entries = signal.get('entry_prices') or []
    indexes = signal.get('entry_numbers') or []
    if entries:
        for i, value in enumerate(entries):
            lines.append(f"Entry {indexes[i] if i < len(indexes) else i + 1}: {value}")
    elif signal.get('entry_price'):
        label = f'Entry {indexes[0]}' if indexes and indexes[0] != 1 else 'Entry'
        lines.append(f"{label}: {signal['entry_price']}")
    if signal.get('stop_loss'):
        lines.append(f"SL: {signal['stop_loss']}")
    indexes = signal.get('take_profit_numbers') or []
    for i, tp in enumerate(signal.get('take_profits') or []):
        lines.append(f'TP{indexes[i] if i < len(indexes) else i + 1}: {tp}')
    if signal.get('support_levels'):
        lines.append('Support: ' + ', '.join(signal['support_levels']))
    if signal.get('resistance_levels'):
        lines.append('Resistance: ' + ', '.join(signal['resistance_levels']))
    return '\n'.join(lines)
