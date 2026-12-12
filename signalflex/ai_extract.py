"""Replica extraction rules: a non-AI parser, the AI prompt/schema and verification.

The AI is a transcriber, not an analyst. Every price it returns must be found
verbatim in the authorized input (the text, or the text visible in the image),
and anything it cannot read for certain is held for owner review. Nothing here
ever fills in, rounds or "corrects" a trading value.
"""
import ast
import re
from decimal import Decimal, InvalidOperation

NUM = r'(\d{1,7}(?:[.,]\d{1,8})?)'
SPECIAL_SYMBOLS = ('GOLD', 'SILVER', 'US30', 'NAS100', 'US100', 'SPX500', 'US500', 'GER40', 'GER30', 'UK100',
    'USOIL', 'UKOIL', 'WTI', 'BRENT', 'XAUUSD', 'XAGUSD', 'DXY', 'JPN225', 'HK50')
QUOTES = 'USDT|USDC|USD|EUR|GBP|JPY|CHF|AUD|CAD|NZD|BTC|ETH'
SYMBOL_RE = re.compile(r'(?<![A-Z0-9])(' + '|'.join(SPECIAL_SYMBOLS) + r'|[A-Z]{2,6}/?(?:' + QUOTES + r'))(?![A-Z0-9])')
DIRECTION_RE = re.compile(r'(?<![A-Z])(BUY|SELL|LONG|SHORT)(?![A-Z])')
SL_RE = re.compile(r'(?<![A-Z])(?:SL|S/L|STOP\s*LOSS|STOPLOSS)\s*[:=@\-]?\s*' + NUM)
TP_RE = re.compile(r'(?<![A-Z])(?:TP|T/P|TAKE\s*PROFIT|TARGET)(?:\s*\d(?![\d.,]))?\s*[:=@\-]?\s*' + NUM)
ENTRY_RE = re.compile(r'(?<![A-Z])(?:ENTRY|ENTER|PRICE|@|AT)\s*(?:ZONE|PRICE|POINT|AREA)?\s*[:=@\-]?\s*' + NUM
    + r'(?:\s*(?:-|–|TO|/|~)\s*' + NUM + ')?')
DIRECT_ENTRY_RE = re.compile(r'(?<![A-Z])(?:BUY|SELL|LONG|SHORT)(?:\s+(?:LIMIT|STOP|NOW|MARKET))?\s+(?:[A-Z0-9/]{3,10}\s+)?(?:(?:LIMIT|STOP|NOW|MARKET)\s+)?@?\s*'
    + NUM + r'(?:\s*(?:-|–|TO|/|~)\s*' + NUM + ')?')

PRICE_FIELDS = ('entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss')
LIST_FIELDS = ('take_profits', 'support_levels', 'resistance_levels')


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
        return Decimal(text).normalize()
    except InvalidOperation:
        return None


def numbers_in(text):
    return {n for n in (number(m) for m in re.findall(r'\d[\d,]*(?:\.\d+)?', text or '')) if n is not None}


def empty_signal():
    return {'is_trading_signal': False, 'symbol': None, 'direction': None, 'order_type': None,
        'entry_price': None, 'entry_zone_low': None, 'entry_zone_high': None, 'stop_loss': None,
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


def rule_parse(text):
    """Deterministic parser for plain-text signals. Returns a signal dict and
    whether it found the minimum set (symbol, direction, entry, SL or TP)."""
    signal = empty_signal()
    upper = (text or '').upper()
    signal['timeframe'] = interval(text)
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
    entry = DIRECT_ENTRY_RE.search(upper) or ENTRY_RE.search(upper)
    if entry:
        low, high = entry.group(1), entry.group(2)
        if high:
            signal['entry_zone_low'], signal['entry_zone_high'] = low, high
        else:
            signal['entry_price'] = low
    stops = list(dict.fromkeys(SL_RE.findall(upper)))
    if len(stops) == 1:
        signal['stop_loss'] = stops[0]
    elif stops:
        signal['uncertain_fields'].append('stop_loss')
    signal['take_profits'] = list(dict.fromkeys(TP_RE.findall(upper)))
    has_entry = bool(signal['entry_price'] or signal['entry_zone_low'])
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
    if not (signal.get('entry_price') or signal.get('entry_zone_low')):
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
        differing = [k for k in ('symbol', 'direction', 'entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss', 'take_profits')
            if theirs[k] not in (None, []) and mine[k] != theirs[k]]
        if differing:
            issues.append('The AI and the rule parser disagree on: ' + ', '.join(differing) + '.')
    issues += consistency(signal)
    return issues


def consistency(signal):
    """Flag (never fix) levels that contradict the stated direction."""
    direction = signal.get('direction')
    entries = [number(signal.get(f)) for f in ('entry_price', 'entry_zone_low', 'entry_zone_high')]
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
    elif signal.get('entry_price'):
        lines.append(f"Entry: {signal['entry_price']}")
    if signal.get('stop_loss'):
        lines.append(f"SL: {signal['stop_loss']}")
    for i, tp in enumerate(signal.get('take_profits') or [], 1):
        lines.append(f'TP{i}: {tp}')
    if signal.get('support_levels'):
        lines.append('Support: ' + ', '.join(signal['support_levels']))
    if signal.get('resistance_levels'):
        lines.append('Resistance: ' + ', '.join(signal['resistance_levels']))
    return '\n'.join(lines)
