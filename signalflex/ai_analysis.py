"""Private AI analysis of copy-restricted channels the owner's own account belongs to.

The owner opts in per source. A watcher reads new posts with the source's own
collector account (text and the first image), queues them for the AI engine, and
the engine writes a short organized analysis in its own words, posted to the
owner's verified private destination group. Only structured analysis is sent.
Original text and imagery stay private, subject to server retention controls.
"""
import asyncio
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from signalflex import ai_extract, signal_format, restricted_posts
from signalflex.error_location import error_location
from signalflex.ai_signal_math import risk_reward as risk_reward
from signalflex.ai_extract import number, numbers_in, price_value

log = logging.getLogger('signalflex.ai.sources')
try:
    DHAKA = ZoneInfo('Asia/Dhaka')
except ZoneInfoNotFoundError:
    DHAKA = timezone(timedelta(hours=6))
MAX_IMAGE_BYTES = 10 * 1024 * 1024
FETCH_LIMIT = 20
ALBUM_SETTLE_SECONDS = 3
IMAGE_MIMES = ('image/jpeg', 'image/png', 'image/webp')

STR = {'type': 'STRING', 'nullable': True}
LIST = {'type': 'ARRAY', 'items': {'type': 'STRING'}}
SCHEMA = {'type': 'OBJECT', 'properties': {
    'kind': {'type': 'STRING', 'enum': ['signal', 'update', 'analysis', 'news', 'other']},
    'classification': {'type': 'STRING', 'enum': list(signal_format.CLASSIFICATIONS)},
    'symbol': STR,
    'direction': {'type': 'STRING', 'enum': ['BUY', 'SELL'], 'nullable': True},
    'order_type': {'type': 'STRING', 'enum': ['market', 'limit', 'stop'], 'nullable': True},
    'entry_price': STR, 'entry_zone_low': STR, 'entry_zone_high': STR, 'stop_loss': STR,
    'entry_prices': LIST, 'take_profits': LIST,
    'zones': {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
        'label': {'type': 'STRING'}, 'low': STR, 'high': STR}, 'required': ['label', 'low']}},
    'key_levels': LIST,
    'timeframe': STR,
    'market': {'type': 'STRING', 'enum': ['forex', 'gold', 'crypto', 'indices', 'stocks', 'commodities', 'other'], 'nullable': True},
    'risk': STR,
    'bias': {'type': 'STRING', 'enum': ['bullish', 'bearish', 'neutral'], 'nullable': True},
    'analysis': {'type': 'STRING'},
    'headline': STR,
    'visible_text': {'type': 'STRING'},
    'chart_labels': {'type': 'ARRAY', 'items': {'type': 'OBJECT', 'properties': {
        'role': {'type': 'STRING', 'enum': ['entry', 'stop', 'target', 'current',
            'zone_low', 'zone_high', 'support', 'resistance']},
        'price': {'type': 'STRING'}, 'evidence': {'type': 'STRING'}},
        'required': ['role', 'price', 'evidence']}},
    'uncertain_fields': LIST},
    'required': ['kind', 'classification', 'symbol', 'direction', 'entry_price', 'stop_loss', 'take_profits', 'zones',
        'analysis', 'visible_text', 'uncertain_fields', 'chart_labels']}

PROMPT = """You read one new post from a trading channel the owner is a member of (text and/or a chart image)
and write a private analysis for the owner's own trading bots.

Rules:
- First identify chart_labels independently of the trade fields. For each readable position-tool price tag,
  record role entry/stop/target/current, exact price, and brief visual evidence identifying its boundary.
  On TradingView the live quote often has a countdown timer and a dotted horizontal line. It can overlap
  a separate grey entry tag immediately below/above it. Read BOTH tags; never substitute the larger live
  quote for the grey tag. Entry is the labeled shared risk/reward boundary, not the last candle price.
  Include current separately when visible, even though it must not become a trade level.
  For each entry/SL/TP extracted from an image, a matching role-specific chart_labels entry is required.
  If the actual entry tag is obscured, leave entry null rather than using current. For text-only inputs use [].
  Never reconstruct a tag from RR, distance labels or known previous examples.
  Keep chart_labels and structured fields consistent: a uniquely read explicit entry tag belongs in entry_price;
  do not leave entry_price empty after identifying that exact tag. A single entry line is not an entry zone.
  Attached position-tool price tags on the right axis are not ordinary scale ticks or automatically bid quotes.
  Use the tool relationship: grey shared-boundary Entry tag versus the separate countdown/live quote tag.
  Tag collision avoidance may offset labels vertically; proximity alone is not evidence of unreadable digits.
  A colored reward endpoint tag is TP, not the live quote just because both are green.
  Trace each tag to the position-tool endpoint versus the separate countdown/dotted live-quote line.
  The stop endpoint can be above Entry (SELL) or below Entry (BUY); never infer role from color alone.
  Do not copy nearby demand/supply rectangle bounds into entry_zone_low/high unless explicitly an entry range.
- For a zone-only chart, identify its actual marked boundaries as zone_low/zone_high (or an explicitly
  marked support/resistance line) in chart_labels. Use the channel's visible green demand/buy-interest
  and red supply/sell-interest annotations as context, not as invented orders or guaranteed reactions.
  A circle highlights an area; it is not a stop-loss price. A TARGET line is a target, not proof it was hit.
  Describe the marked zone and any explicitly labelled target in concise Bangla even if no Entry/SL exists.
  An UPDATE caption remains an update; never turn an earlier zone/target into a fresh instruction.
- Use simple, natural Bangla for analysis and risk. Keep symbols, BUY/SELL and numeric values unchanged.
  Explain updates/results directly without presenting them as new orders.
  For ordinary text or non-chart images, briefly describe only what is actually provided; do not invent trading relevance.
  A greeting is a greeting, not a market view. A pizza photo is food, not a chart:
  e.g. "এটি পিৎজার ছবি; বাজার বা ট্রেডের তথ্য নেই।" Only say this when the actual image supports it.
  Economic releases, central bank rate decisions and market-moving headlines are kind news, classification MARKET NEWS.
  For news, write one brief paraphrased Bangla headline without prices in headline. Do not use chart fields.
  Personal questions, banter and anecdotes about a personal trade are chat even when they mention BUY, TP or SL.
  A complete trade with symbol, side and levels is a signal regardless of sender. Keep any wait
  instruction alongside the trade. BUY ZONE or SELL ZONE with SL or TP is a signal even when
  confirmation or rejection is required. Without SL or TP, keep the entry zone as analysis.
  For non-trading posts use kind other, classification GENERAL MESSAGE, null trading fields and empty level arrays.
  Mixed posts must be understood as a whole: a greeting accompanying a real chart does not erase the chart.
  Do not guess why someone posted a photo. Explain their reason only if the supplied caption/context states it.
  headline: a short natural Bangla title describing the actual subject (e.g. "পিৎজার ছবি", "সকালের শুভেচ্ছা",
  "গোল্ডের সাপোর্ট পরীক্ষা"). No prices, invented motives, generic MARKET VIEW, or unprovided trade advice.
  A clearly labeled new trade in an image must be extracted as a signal with all readable Entry, SL and TP values;
  do not downgrade it to a generic market view. A chart without explicit trade instructions remains analysis.
  Never claim an update belongs to a specific earlier signal unless the input identifies it.
- classification must be exactly one of: NEW BUY SIGNAL, NEW SELL SIGNAL, SIGNAL UPDATE,
  STOP LOSS UPDATE, TAKE PROFIT UPDATE, BREAK EVEN UPDATE, SIGNAL CANCELLED, TRADE CLOSED,
  GENERAL MESSAGE, MARKET NEWS, UNVERIFIED SIGNAL. Use NEW only for an explicit new trade instruction.
  An update/result, cancellation, close, chat, market view or educational mention of BUY/SELL is never a new trade.
  If the text and image disagree, keep the supplied facts, mark conflicting fields uncertain and use UNVERIFIED SIGNAL;
  never silently choose the image or text, change BUY to SELL, or invent a missing price.
- entry_prices: for multiple numbered entries give every price in order, leaving entry_price null.
  A list index (Entry 1, E2, TP3) is never itself a price. OPEN is not a price.
- take_profits must include EVERY supplied target in its original order, with no fixed target count.
- Every price must be copied exactly as written or labelled in the post (same digits and decimals), as a string.
  Never round, estimate, complete or invent a price, and never read a price off the chart shape or candles.
- Only report a value the post clearly states or labels. Missing values are null or an empty list.
- direction: BUY or SELL when explicitly stated, or unambiguously encoded by a labeled TradingView
  long/short position tool: entry is the shared boundary, profit above and stop below means BUY;
  profit below and stop above means SELL. Red is the risk/stop region, NOT automatically SELL;
  green is the reward/target region, NOT automatically BUY. Ordinary colored supply/demand zones
  alone are not an entry instruction. Never infer direction from candle color.
  Read exact price tags attached to entry/stop/target boundaries only. The current-price ticker,
  axis ticks, risk/reward distances and ratio labels are NOT entry/SL/TP prices. If tags overlap,
  are hidden or unreadable, leave those prices missing; never calculate them from pixels or past results.
  A labeled position tool can supply a signal without BUY/SELL words, unless caption/context says
  waiting, confirmation needed, rejection needed, no entry, result or an existing-trade update.
  WAITING and REJECTION NEEDED alone do not create an entry.
  ENTERED is an existing-trade update. SL CTC means move stop to cost/break-even; do not invent the cost.
  BOOKING partial profit, TARGET HIT, RESULT and achieved RR summaries are updates, not new targets.
  Past 1:2 or 1:7 results do not authorize new TP/SL values or imply future performance.
- order_type: limit, stop or market only when stated (e.g. "buy limit", "sell stop", "buy now").
- zones: every zone or area the post marks or names (demand, supply, support, resistance, order block, FVG, target area...),
  with its label and its price range from low to high exactly as written. One price only: put it in low, leave high null.
- Never derive an exact zone boundary from the nearest axis tick or estimate an unlabeled line. Leave it null.
  Keep the zone's descriptive label (demand/support or supply/resistance) even when both bounds are null.
  Keep labels distinct: buy zone, sell zone, demand, supply, support, resistance, entry, order block, target area, FVG.
  Put all additional marked entry ranges and levels into zones. Do not omit a zone because there is a trade.
  If the chart explicitly says WAIT, REJECTION NEEDED or WAIT FOR CONFIRMATION include that exact mark in visible_text.
  A circle-highlighted zone still belongs in zones with null bounds if its meaning is visible but digits are absent.
- Never claim a zone was touched, rejected or broken unless the visible candles clearly demonstrate it.
- key_levels: other single price levels the post names, as plain price strings only (e.g. "3577.00"), never objects.
- timeframe: the chart timeframe as shown (e.g. M1, M5, M15, H1, H4, D1), read from the chart header or the post.
  A 15 in the chart header interval slot means M15. Never use an axis price. Return a unit-bearing timeframe (e.g. M1 for the chart's one-minute interval), never a bare number.
- market: forex, gold, crypto, indices, stocks, commodities or other, from the symbol.
- analysis: one or two clear sentences (at most 25 words) in your OWN words: why this trade or view, what the setup is
  (trend, zone, breakout, rejection...). State the concrete setup or result directly. Omit filler such as "this chart shows" or "this post tracks price action". Do not repeat the symbol, timeframe or prices already in structured fields. Do not invent a reason or hide uncertainty.
- risk: ONE short sentence only when the chart or post shows a weak zone or a real chance the market turns against the
  trade (e.g. "Strong resistance just above entry"); otherwise null. Never a generic disclaimer.
- visible_text: transcribe the exact visible labels and prices together, including BUY ZONE / SELL ZONE,
  both zone boundaries, entry numbers, every TP number, SL, and any waiting instruction. Use one line
  per label. Never invent a role for an unlabelled number. Used only to check facts, never posted.
  Skip the plain axis scale and any other text. Include the grey entry boundary tag even when
  a brighter live quote sits next to it. Do not drop it in favor of the countdown quote.
- Do not assign order_type market solely because candles reached a zone. No explicit order type means null.
  Do not fill zones from axis scale prices: a rectangle without its own exact boundary tags stays unpriced.
- uncertain_fields: name every field that is blurry, cut off, ambiguous or that you are not fully sure of.
- kind: "signal" if it gives a new trade with an entry and a stop loss or take profit; "update" for news about an
  earlier trade (TP hit, SL hit, move SL to entry, close now, running in profit); "analysis" for a market view, levels or
  zones without a full trade; "news" for market news; "other" for anything that is not trading content (greetings, ads, chat).
- uncertain_fields lists only fields you filled in but are unsure of. A value the post does not give is null, not uncertain.
- Use exact field paths in uncertain_fields, without explanations: zones[0].low, zones[0].high, zones[0].label, key_levels[0], entry_price, stop_loss, take_profits[0]. Indexes refer to your returned arrays. Boundary uncertainty belongs to low/high, not the whole zones field. A doubtful individual key level must not mark all key_levels uncertain. Use the whole field only when its entire meaning is uncertain. Keep explanations out of these identifiers; never remove a real uncertainty just to produce a signal.
"""


NOTE_LIMIT = 180
MARKETS = {'forex': 'Forex', 'gold': 'Gold', 'crypto': 'Crypto', 'indices': 'Index', 'stocks': 'Stock',
    'commodities': 'Commodity', 'other': None}
FIELD_NAMES = {'entry_price': 'Entry', 'entry_zone_low': 'Entry', 'entry_zone_high': 'Entry', 'stop_loss': 'SL',
    'take_profits': 'TP', 'key_levels': 'Level', 'zones': 'Zone', 'symbol': 'Symbol', 'direction': 'BUY/SELL'}


def short_sentence(value, limit=NOTE_LIMIT):
    """The AI's note cut to its first sentence and at most `limit` characters."""
    text = ' '.join(str(value or '').split())
    sentences = []
    for part in text.replace('! ', '!\n').replace('? ', '?\n').replace('. ', '.\n').split('\n'):
        if len(sentences) == 2 or len(' '.join(sentences + [part])) > limit and sentences:
            break
        sentences.append(part)
    text = ' '.join(sentences)
    if len(text) > limit:
        text = text[:limit - 1].rsplit(' ', 1)[0].rstrip(',;:') + '…'
    return text


def reminder(issues):
    """One short line for the post; the full reasons stay on the dashboard."""
    unverified, other = [], []
    for issue in issues:
        words = issue.split()
        if issue.endswith('was not found in the post.') and len(words) >= 2:
            unverified.append(f"{FIELD_NAMES.get(words[0], words[0])} {words[1]}")
        elif issue.startswith('Image-only prices'):
            other.append('image-only prices, compare with original')
        elif issue.startswith('Two readings'):
            other.append('two readings differ')
        elif issue.startswith('Unclear:'):
            fields = [FIELD_NAMES.get(f.strip(' .'), f.strip(' .')) for f in issue[8:].split(',')]
            other.append('unclear ' + ', '.join(dict.fromkeys(fields)))
        elif 'Stop loss is not' in issue:
            other.append('SL on wrong side')
        elif 'take profit is not' in issue:
            other.append('TP on wrong side')
        else:
            other.append(issue.rstrip('.').lower()[:40])
    parts = (['not in post: ' + ', '.join(dict.fromkeys(unverified))] if unverified else []) + list(dict.fromkeys(other))
    return ('⚠️ Check: ' + '; '.join(parts[:3]))[:140]


def prompt(text):
    result = PROMPT
    if text:
        result += '\nText of the post (verbatim):\n<<<\n' + text + '\n>>>\n'
    return result


def clean(raw, *, source_text=None):
    def value(v):
        return str(v).strip()[:40] if v not in (None, '') else None
    def price(v):
        # Preserve every supplied digit; only legacy object-shaped answers need
        # price_value's recovery logic.
        return v.strip() if isinstance(v, str) and number(v) is not None else price_value(v)
    result = {
        'classification': raw.get('classification') if raw.get('classification') in signal_format.CLASSIFICATIONS else None,
        'kind': raw.get('kind') if raw.get('kind') in ('signal', 'update', 'analysis', 'news', 'other') else 'other',
        'symbol': ai_extract.canonical_symbol(value(raw.get('symbol'))),
        'direction': raw.get('direction') if raw.get('direction') in ('BUY', 'SELL') else None,
        'order_type': raw.get('order_type') if raw.get('order_type') in ('market', 'limit', 'stop') else None,
        'timeframe': value(raw.get('timeframe')),
        'bias': raw.get('bias') if raw.get('bias') in ('bullish', 'bearish', 'neutral') else None,
        'market': raw.get('market') if raw.get('market') in MARKETS else None,
        'risk': short_sentence(raw.get('risk'), 120) or None,
        'analysis': short_sentence(raw.get('analysis')),
        'headline': short_sentence(raw.get('headline'), 70),
        'visible_text': str(raw.get('visible_text') or '')[:6000],
        'uncertain_fields': [str(v)[:240] for v in raw.get('uncertain_fields') or [] if str(v).strip()][:12],
        'chart_labels': [{'role': v.get('role'), 'price': price(v.get('price')),
            'evidence': str(v.get('evidence') or '')[:240]}
            for v in raw.get('chart_labels') or [] if isinstance(v, dict)
            and v.get('role') in ('entry', 'stop', 'target', 'current', 'zone_low', 'zone_high',
                'support', 'resistance') and price(v.get('price'))][:24],
    }
    for field in ('entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss'):
        result[field] = price(raw.get(field))
    for field in ('entry_prices', 'take_profits', 'key_levels'):
        items = raw.get(field)
        items = items if isinstance(items, list) else []
        cleaned = [p for p in map(price, items) if p]
        result[field] = cleaned if field != 'key_levels' else list(dict.fromkeys(cleaned))
        if field == 'key_levels':
            # Uncertainty indexes refer to raw arrays; cleaning may remove or
            # deduplicate elements. Never let a shifted index clear a doubt.
            mapped = []
            for name in result['uncertain_fields']:
                match = re.fullmatch(r'key_levels\[(\d+)\]', name)
                if match:
                    index = int(match[1])
                    target = price(items[index]) if index < len(items) else None
                    name = (f'key_levels[{result[field].index(target)}]'
                            if target in result[field] else 'key_levels')
                mapped.append(name)
            result['uncertain_fields'] = mapped
    result['zone_context'] = [str(zone['label']).strip()[:40]
        for zone in raw.get('zones') or [] if isinstance(zone, dict) and zone.get('label')]
    zones = []
    for zone in raw.get('zones') or []:
        if isinstance(zone, dict) and price_value(zone.get('low')):
            zones.append({'label': str(zone.get('label') or 'Zone').strip()[:40], 'low': price_value(zone.get('low')),
                'high': price_value(zone.get('high'))})
    result['zones'] = zones
    if result['kind'] in ('other', 'news'):
        # Never let stray provider fields leak into machine data, ledger or delivery.
        for field in ('entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss', 'direction',
                      'symbol', 'order_type', 'timeframe', 'risk', 'bias'):
            result[field] = None
        for field in ('entry_prices', 'take_profits', 'zones', 'key_levels', 'chart_labels'):
            result[field] = []
    result['classification'] = signal_format.classification(result, source_text=source_text)
    if result['kind'] == 'signal' and result['classification'] == 'GENERAL MESSAGE':
        result['kind'] = 'analysis'
    return result


def prices(item):
    values = [(f, item.get(f)) for f in ('entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss') if item.get(f)]
    values += [('entry_prices', v) for v in item.get('entry_prices') or []]
    values += [('take_profits', v) for v in item.get('take_profits') or []]
    values += [('key_levels', v) for v in item.get('key_levels') or []]
    for zone in item.get('zones') or []:
        values += [('zones', zone[k]) for k in ('low', 'high') if zone.get(k)]
    return values


def comparable(item):
    """Compare the structured facts used in the caption/chart, not prose wording."""
    def label(value):
        return ' '.join(str(value or '').casefold().split())
    timeframe = minutes(item.get('timeframe'))
    return {**{f: item.get(f) for f in ('kind', 'symbol', 'direction', 'order_type', 'bias', 'market')},
        'timeframe': timeframe if timeframe is not None else label(item.get('timeframe')),
        **{f: number(item.get(f)) for f in ('entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss')},
        # TP order is meaningful (TP1, TP2); levels and named zones are unordered.
        'entry_prices': [number(v) for v in item.get('entry_prices') or []],
        'take_profits': [number(v) for v in item.get('take_profits') or []],
        'key_levels': sorted({number(v) for v in item.get('key_levels') or []}, key=repr),
        'zones': sorted({(label(z.get('label')), number(z.get('low')), number(z.get('high')))
            for z in item.get('zones') or []}, key=repr)}


def verify(item, *, source_text=None, check=None, image=False, standardized=False):
    """Return reasons for review. Text prices must occur in the actual input.
    Matching AI image readings are consistency evidence, not independent verification."""
    issues = []
    if item['kind'] == 'signal':
        if not item.get('symbol'):
            issues.append('Symbol could not be read.')
        if not item.get('direction'):
            issues.append('BUY/SELL could not be read.')
        if not (item.get('entry_price') or item.get('entry_prices') or item.get('entry_zone_low')):
            issues.append('No entry could be read.')
    # A value the post simply does not give is not a doubt; only filled-in fields count.
    unclear = sorted({f for f in item.get('uncertain_fields') or []
        if standardized or item.get(f) not in (None, [], '')})
    if unclear:
        issues.append('Unclear: ' + ', '.join(unclear) + '.')
    source_numbers = numbers_in(source_text)
    image_numbers = numbers_in(item.get('visible_text')) if image else set()
    image_only = False
    for field, price in prices(item):
        parsed = number(price)
        if parsed is None or parsed not in source_numbers | image_numbers:
            issues.append(f'{field} {price} was not found in the post.')
        elif parsed not in source_numbers:
            image_only = True
    if image_only:
        issues.append('Image-only prices rely on AI reading; verify them against the original image.')
    if check is not None:
        first, second = comparable(item), comparable(check)
        differing = [k for k, v in first.items() if second[k] != v]
        if differing:
            issues.append('Two readings of the image disagree on: ' + ', '.join(differing) + '.')
    if not standardized or signal_format.classification(item) not in signal_format.UPDATE_CLASSES:
        issues += ai_extract.consistency(item)
    if standardized:
        issues += signal_format.level_issues(item)
        if source_text and item['kind'] == 'signal' and signal_format.classification(item) not in signal_format.UPDATE_CLASSES:
            rule, _ = ai_extract.rule_parse(source_text)
            uncertain = set(rule.get('uncertain_fields') or [])
            different = []
            for field in ('symbol', 'direction', 'order_type', 'entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss'):
                value = rule.get(field)
                if value is not None and field not in uncertain:
                    actual = item.get(field)
                    matches = number(value) == number(actual) if field in ('entry_price', 'entry_zone_low', 'entry_zone_high', 'stop_loss') else value == actual
                    if not matches:
                        different.append(field)
            if rule.get('take_profits') and [number(p) for p in rule['take_profits']] != [number(p) for p in item.get('take_profits') or []]:
                different.append('take_profits')
            if different:
                issues.append('Source text and extracted facts conflict on: ' + ', '.join(different) + '.')
        if item.get('classification') == 'UNVERIFIED SIGNAL':
            issues.append('Signal classification is unverified.')
    return list(dict.fromkeys(issues))


def minutes(timeframe):
    """'M5' / '5m' / '5 min' -> 5, 'H1' / '1h' -> 60, 'H4' -> 240, 'D1' -> 1440; None if unclear."""
    import re
    value = (timeframe or '').strip().lower().replace(' ', '')
    match = re.fullmatch(r'([mhdw])(\d+)|(\d+)(m|min|mins|minute|minutes|h|hr|hour|hours|d|day|w|week)', value)
    if not match:
        return None
    unit, count = (match.group(1), match.group(2)) if match.group(1) else (match.group(4)[0], match.group(3))
    return int(count) * {'m': 1, 'h': 60, 'd': 1440, 'w': 10080}[unit]


def chart_read(item, source_text):
    """True when a shown price or the timeframe is not in the provider's text,
    i.e. it was read from the chart image."""
    found = numbers_in(source_text)
    shown = [p for f, p in prices(item) if f != 'zones' or not (item.get('direction') and item['kind'] != 'update')]
    if any(number(p) not in found for p in [*shown, *(item.get('entry_prices') or [])]):
        return True
    tf = (item.get('timeframe') or '').strip().lower()
    text = (source_text or '').lower().replace(' ', '')
    return bool(tf) and tf.replace(' ', '') not in text and timeframe_text(item).lower() not in text


def timeframe_text(item):
    """'M5' / '5m' -> '5M', 'H4' -> '4H', 'D1' -> '1D'; the provider's own text if unclear."""
    tf, mins = item.get('timeframe'), minutes(item.get('timeframe'))
    if not tf:
        return ''
    if mins is None:
        return tf
    for size, unit in ((10080, 'W'), (1440, 'D'), (60, 'H')):
        if mins % size == 0:
            return f'{mins // size}{unit}'
    return f'{mins}M'


def _delivery_fields(item, issues):
    """Use only structured values. Keep provider prose and internal diagnostics off Telegram."""
    item = dict(item, headline=None, analysis='', risk=None)
    doubts = any(not issue.startswith('Image-only prices') for issue in issues)
    for field in ('symbol', 'timeframe'):
        value = ' '.join(str(item.get(field) or '').split())
        if value.upper() in {'NOT PROVIDED', 'NOTPROVIDED', 'UNVERIFIED', 'UNKNOWN', 'N/A', 'NA', 'NONE', '-'}:
            value = ''
        if field == 'timeframe' and value and (value.isdigit() or minutes(value) == 0):
            doubts = True
            value = ''
        item[field] = value or None
    if bool(item.get('entry_zone_low')) != bool(item.get('entry_zone_high')):
        # One edge of a zone is not a single entry price.
        item['entry_zone_low'] = item['entry_zone_high'] = None
        doubts = True
    if item.get('classification') == 'UNVERIFIED SIGNAL':
        doubts = True
    if item.get('kind') == 'signal' and signal_format.level_issues(item):
        doubts = True
    # A disputed price must never be repeated through a detailed reminder.
    return item, ['Verify against the original post'] if doubts else []


def waiting_instruction(text):
    words = ' '.join((text or '').lower().split())
    if re.search(r"\b(?:not|no|never|don't|stop)\s+wait|অপেক্ষা করবেন না", words):
        return None
    if not re.search(r'\b(?:wait(?:ing)?|(?:rejection|confirmation) (?:needed|required))\b|অপেক্ষা|কনফার্মেশন লাগবে', words):
        return None
    if re.search(r'\brejection\b|রিজেকশন', words):
        result = 'rejection from the zone' if 'zone' in words or 'জোন' in words else 'rejection'
    elif re.search(r'\bconfirm(?:ation)?\b|কনফার্মেশন|নিশ্চিত', words):
        result = 'confirmation'
    elif 'candle close' in words:
        result = 'candle close'
        if 'inside the zone' in words:
            result += ' inside the zone'
        if 'before entry' in words:
            result += ' before entry'
    elif 'retest' in words:
        result = 'retest'
    else:
        return '⏳ Wait'
    if re.search(r'\bthen (?:enter|take entry)\b|তারপর এন্ট্রি', words):
        result += ', then enter'
    return '⏳ Wait: ' + result


def marked_levels(item):
    low = number(item.get('entry_zone_low') or item.get('entry_price'))
    high = number(item.get('entry_zone_high'))
    seen = {(low, high)}
    seen.update((number(v), None) for v in item.get('entry_prices') or [])
    lines = []
    for zone in item.get('zones') or []:
        bounds = number(zone['low']), number(zone.get('high'))
        if bounds in seen or (high and bounds == (high, low)):
            continue
        seen.add(bounds)
        label = ' '.join(zone['label'].split())
        if not re.fullmatch(r'[A-Za-z\u0980-\u09ff /-]{1,40}', label):
            label = 'Zone'
        lines.append(f"📍 {label}: {zone['low']}" + (f" – {zone['high']}" if zone.get('high') else ''))
    remaining = [v for v in item.get('key_levels') or [] if (number(v), None) not in seen]
    if remaining:
        lines.append('📍 Levels: ' + ', '.join(remaining))
    return lines


def compose(item, issues, source, posted_at, *, source_text=None, image=False, delivery=False):
    """The standardized post for AI-enabled sources:

        🟢 XAUUSD | BUY SIGNAL
        ⏱ Timeframe / 📍 Entry Zone (or Entry) / 🛑 Stop Loss
        🎯 Take Profit (one target) or TP1..n, each with its own RR
        ━━━ source name, posted date and time (BDT)

    A value the post does not give is left out (nothing is invented). Values read from
    the chart, not the text, get one footnote at the end. Doubts go on one short
    "⚠️ Check:" line. No AI headings and no analysis paragraph."""
    if delivery:
        headline = ' '.join(str(item.get('headline') or '').split())[:70]
        item, issues = _delivery_fields(item, issues)
        if (item.get('kind') == 'news' and not issues and headline and not any(c.isdigit() for c in headline)
                and headline.casefold() not in ' '.join((source_text or '').casefold().split())):
            item['headline'] = headline
    direction, kind, symbol = item.get('direction'), item['kind'], item.get('symbol')
    if kind == 'news':
        icon, title = '📰', 'MARKET NEWS'
    elif kind == 'other':
        icon, title = '💬', 'সাধারণ বার্তা' if not issues else 'বিশ্লেষণ অসম্পূর্ণ'
        symbol = None
        # A non-trading post must never acquire a trade from stray model fields.
        item = {**item, **dict.fromkeys(('direction', 'timeframe', 'entry_price',
            'entry_zone_low', 'entry_zone_high', 'stop_loss', 'risk', 'bias')),
            'entry_prices': [], 'take_profits': [], 'zones': [], 'key_levels': []}
        direction = None
    elif kind == 'update' or item.get('classification') in signal_format.UPDATE_CLASSES:
        kind = 'update'
        icon, title = '🔔', 'TRADE UPDATE'
        if delivery and item.get('classification') in signal_format.UPDATE_CLASSES - {'SIGNAL UPDATE'}:
            title = item['classification']
    elif direction and kind == 'signal' and item.get('classification') != 'GENERAL MESSAGE':
        order = {'limit': ' LIMIT', 'stop': ' STOP'}.get(item.get('order_type'), '')
        icon, title = ('🟢' if direction == 'BUY' else '🔴'), f'{direction}{order} SIGNAL'
    elif kind == 'signal':
        icon, title = '⚪', 'SIGNAL'
    elif item.get('bias') in ('bullish', 'bearish'):
        icon, title = ('📈', 'BULLISH VIEW') if item['bias'] == 'bullish' else ('📉', 'BEARISH VIEW')
    else:
        icon, title = '📊', 'MARKET VIEW'
    headline = item.get('headline')
    if kind in ('other', 'analysis') and not issues and headline and not any(c.isdigit() for c in headline):
        title = headline
    symbol = ai_extract.canonical_symbol(symbol)
    lines = [f'{icon} {symbol} | {title}' if symbol else f'{icon} {title}', '']
    if kind == 'update':
        lines.extend(signal_format.update_facts(source_text))
    if kind == 'news' and headline:
        lines.append(headline)
    if item.get('timeframe'):
        lines.append('⏱ Timeframe: ' + timeframe_text(item))
    if item.get('entry_zone_low') and item.get('entry_zone_high'):
        lines.append(f"📍 Entry Zone: {item['entry_zone_low']} – {item['entry_zone_high']}")
    if item.get("entry_prices") or item.get("entry_price"):
        lines.extend(signal_format.entry_lines(item))
    if item.get('stop_loss'):
        lines.append(f"🛑 Stop Loss: {item['stop_loss']}")
    targets = item.get('take_profits') or []
    ratios = risk_reward(item) if kind != 'update' and not item.get('entry_prices') and not (delivery and issues) else []
    def target_line(name, index, price):
        ratio = ratios[index] if index < len(ratios) else None
        return f'🎯 {name}: {price}' + (f' | RR {ratio}' if ratio else '')
    labels = list(signal_format.numbered(targets, item.get('take_profit_numbers')))
    if len(targets) == 1 and labels[0][0] == 1:
        lines += ['', target_line('Take Profit', 0, targets[0])]
    elif targets:
        lines += [''] + [target_line(f'TP{n}', i, p) for i, (n, p) in enumerate(labels)]
    zones = marked_levels(item)
    if zones:
        lines += [''] + zones
    if kind not in ('other', 'news'):
        wait = waiting_instruction(source_text)
        if not wait and image:
            wait = item.get('_chart_wait')
        if wait:
            lines.append(wait)
    from_chart = image and (item.get('_chart_levels') or chart_read(item, source_text) or
                            (delivery and not source_text and bool(symbol)))
    shown = [i for i in issues if not (from_chart and i.startswith('Image-only prices'))]
    if shown:
        lines += ['', reminder(shown)]
    if item.get('risk'):
        lines += ['⚠️ ' + item['risk']]
    while lines and not lines[-1]:
        lines.pop()
    if from_chart:
        lines.append('🔎 চার্ট থেকে পড়া')
    footer = ' '.join(str(source or '').split())
    if posted_at and posted_at.tzinfo is not None:
        local = posted_at.astimezone(DHAKA)
        when = f"{local.day} {local.strftime('%b')}, {local.strftime('%I:%M %p').lstrip('0')}"
        footer = ' · '.join(filter(None, (footer, when)))
    if footer:
        lines.append('📡 ' + footer)
    text = '\n'.join(line for i, line in enumerate(lines) if line or (i and lines[i - 1]))
    # Both AI senders split long posts into Telegram-safe parts with receipts.
    return text.strip()


def _with_summary(output, summary):
    body, separator, footer = output.rpartition('\n📡 ')
    if not separator:
        return output + '\n💬 ' + summary
    return body + '\n💬 ' + summary + separator + footer


def standardized_compose(item, issues, source, posted_at, *, source_text=None, image=False):
    """Use the owner's latest compact presentation for both AI routes."""
    from signalflex.ai_review_route import safe_reading
    safe = safe_reading(item, issues)
    if safe.get('_verified_levels'):
        return compose(safe, issues, source, posted_at, source_text=source_text, image=image, delivery=True)
    if safe.get('_verified_partial'):
        from signalflex.ai_chart_summary import summarize, headline
        safe = dict(safe, headline=headline(safe))
        output = compose(safe, [], source, posted_at, source_text=source_text, image=image)
        summary = summarize(safe)
        if summary:
            output = _with_summary(output, summary)
        return output
    output = compose(safe, ['Unverified details omitted; see original'] if issues else [], source, posted_at,
        source_text=source_text, image=image)
    # Keep a useful, short interpretation. Never reintroduce disputed prices
    # through free-form prose after the structured fields have been cleared.
    summary = safe.get('analysis') if not issues else None
    if issues and safe.get('kind') == 'update':
        summary = 'আগের ট্রেডের আপডেট এসেছে। পরিবর্তিত লেভেল স্পষ্ট নয়, তাই নতুন অর্ডার বা দাম যোগ করা হয়নি।'
    elif issues:
        summary = 'তথ্যগুলো নিশ্চিতভাবে বোঝা যায়নি। মূল পোস্টটি দেখুন; অনুমান করে Entry, SL বা TP যোগ করা হয়নি।'
    if summary:
        output = _with_summary(output, summary)
    return output


def message_hash(source_id, message_id):
    return hashlib.sha256(f'restricted-source:{source_id}:{message_id}'.encode()).hexdigest()


def is_stale(posted_at, max_age_minutes, now=None):
    if not posted_at or not max_age_minutes:
        return False
    return (now or datetime.now(timezone.utc)) - posted_at > timedelta(minutes=max_age_minutes)


# ---------------------------------------------------------------- source watcher

class SourceImageUnavailable(RuntimeError):
    """Expected original media could not be read; do not advance its checkpoint."""


class SourceTextTooLong(RuntimeError):
    """The original exceeds storage limits; do not silently truncate it."""


def expects_image(message):
    if getattr(message, 'sticker', None):
        return False
    return bool(getattr(message, 'photo', None)) or getattr(getattr(message, 'document', None), 'mime_type', None) in IMAGE_MIMES


async def image_of(client, message):
    """The post's image as bytes, or (None, None). Read with the owner's own account."""
    photo, document = getattr(message, 'photo', None), getattr(message, 'document', None)
    if getattr(message, 'sticker', None):
        return None, None
    if photo:
        mime = 'image/jpeg'
    elif document is not None and getattr(document, 'mime_type', None) in IMAGE_MIMES:
        mime = document.mime_type
    else:
        return None, None
    if getattr(getattr(message, 'media', None), 'ttl_seconds', None):
        return None, None
    size = getattr(getattr(message, 'file', None), 'size', None) or 0
    if size > MAX_IMAGE_BYTES:
        return None, None
    with restricted_posts.measure('download'):
        data = await client.download_media(message, file=bytes)
    if not data or len(data) > MAX_IMAGE_BYTES:
        return None, None
    return bytes(data), mime


def group_posts(messages, now=None):
    """Messages (oldest first) grouped into posts; a trailing album that may still be
    arriving is left for the next round. Returns (posts, complete)."""
    now = now or datetime.now(timezone.utc)
    posts = []
    for message in messages:
        group = getattr(message, 'grouped_id', None)
        if group and posts and getattr(posts[-1][0], 'grouped_id', None) == group:
            posts[-1].append(message)
        else:
            posts.append([message])
    if posts and getattr(posts[-1][0], 'grouped_id', None) and len(posts[-1]) < 10 \
            and (now - posts[-1][-1].date).total_seconds() < ALBUM_SETTLE_SECONDS:
        return posts[:-1], False
    return posts, True


async def enabled_sources(pool):
    return await pool.fetch('''SELECT s.id,s.title,s.telegram_peer_id,s.ai_own_channel,a.label FROM sources s
        JOIN account_sources x ON x.source_id=s.id JOIN accounts a ON a.id=x.account_id
        WHERE s.ai_analysis AND s.copying_restricted AND s.archived_at IS NULL AND a.enabled AND a.archived_at IS NULL ORDER BY s.id''')


async def owns_channel(client, peer):
    """True when the collector account created the channel or is one of its admins (the owner
    controls it), False when it is only a member, None if unknown."""
    try:
        entity = await client.get_entity(peer)
    except Exception:  # unknown: treat as not owned
        return None
    if getattr(entity, 'creator', False):
        return True
    return getattr(entity, 'admin_rights', None) is not None


async def poll_source_edits(pool, client, source):
    """Recheck at most 50 recent, already captured standardized source posts.

    This never discovers older history. Legacy combined album jobs stay untouched;
    new album members have their own source identity and revision receipts.
    """
    from signalflex.ai_revisions import enqueue_source_revision
    from signalflex.collector import require_group_message
    peer = int(source['telegram_peer_id'])
    rows = await pool.fetch('''SELECT * FROM (
        SELECT DISTINCT ON (telegram_message_id) * FROM ai_jobs
        WHERE source_id=$1 AND origin='restricted_source' AND telegram_message_id>0
        AND standardized_output AND posted_at>=now()-interval '24 hours'
        ORDER BY telegram_message_id,revision DESC
        ) current_versions ORDER BY created_at DESC LIMIT 50''', source['id'])
    # Owner-upload replays keep attribution/source_message_ids but deliberately
    # have no Telegram message identity. Never pass their NULL IDs to Telethon,
    # and never turn an edited source into a revision of a manual test replay.
    singles = [row for row in rows if isinstance(row['telegram_message_id'], int)
        and row['telegram_message_id'] > 0
        and len(row['source_message_ids'] or [row['telegram_message_id']]) == 1]
    if not singles:
        return 0
    messages = await client.get_messages(peer, ids=[row['telegram_message_id'] for row in singles])
    found = {message.id: message for message in messages if message is not None}
    queued = 0
    for row in singles:
        message = found.get(row['telegram_message_id'])
        if message is None:
            continue  # deletion is not a replacement signal
        require_group_message(peer, message)
        edited_at = getattr(message, 'edit_date', None)
        if edited_at is None or (row['source_edited_at'] is not None and edited_at <= row['source_edited_at']):
            continue
        text = getattr(message, 'message', None) or None
        if text is not None and len(text) > 8000:
            raise SourceTextTooLong('Edited source text exceeds 8000 characters; nothing truncated or sent')
        trusted = await restricted_posts.trusted_sender(client, peer, message)
        reason = restricted_posts.drop_reason(text, trusted, expects_image(message))
        if reason:
            await restricted_posts.remember_drop(pool, source['id'], message.id, reason)
            continue
        if trusted and not text and getattr(message, 'sticker', None):
            text = 'Sticker'
        image, mime = await image_of(client, message)
        if expects_image(message) and image is None:
            raise SourceImageUnavailable('Edited source image is unavailable; revision not captured or sent')
        if text is None and image is None:
            continue
        async with pool.acquire() as conn, conn.transaction():
            revision, created = await enqueue_source_revision(conn, source_id=source['id'],
                telegram_message_id=message.id, source_label=source['title'], text=text, image=image,
                mime=mime, posted_at=row['posted_at'], edited_at=edited_at, own_channel=row['own_channel'],
                standardized_output=True, source_message_ids=[message.id],
                standardized_free_only=row['standardized_free_only'],
                standardized_connection_id=row['standardized_connection_id'])
            if created:
                await restricted_posts.annotate(conn, revision['id'], trusted, [message])
            queued += created
    return queued


async def poll_source(pool, client, source, *, config=None, wake=None):
    from signalflex.collector import require_group_message
    peer = int(source['telegram_peer_id'])
    checkpoint = await pool.fetchval('SELECT last_message_id FROM ai_source_checkpoints WHERE source_id=$1', source['id'])
    if checkpoint is None:
        # Start at the newest post: never flood the group with the channel's history.
        latest = await client.get_messages(peer, limit=1)
        tip = latest[0].id if latest else 0
        await pool.execute('''INSERT INTO ai_source_checkpoints(source_id,last_message_id,last_polled_at) VALUES($1,$2,now())
            ON CONFLICT(source_id) DO NOTHING''', source['id'], tip)
        return 0
    messages = []
    with restricted_posts.measure('poll'):
        async for message in client.iter_messages(peer, min_id=checkpoint, reverse=True, limit=FETCH_LIMIT):
            require_group_message(peer, message)
            if message.id > checkpoint:
                messages.append(message)
    await pool.execute('''UPDATE ai_source_checkpoints SET last_polled_at=now()
        WHERE source_id=$1 AND (last_polled_at IS NULL OR last_polled_at<now()-interval '15 seconds')''', source['id'])
    posts, _ = group_posts(messages)
    if config and config.get('standardized_output'):
        # Each member retains its own bytes, caption, timestamp and edit identity.
        # Restricted originals stay private. Never replay legacy held jobs.
        posts = [[message] for post in posts for message in post]
    own = None
    if posts:
        # Once seen as the owner's channel it stays so: a failed lookup, or a second collector account
        # that is only a member, must not switch the original picture off.
        try:
            entity = await client.get_entity(peer)
        except Exception:
            entity = None
        own = bool(getattr(entity, 'creator', False) or getattr(entity, 'admin_rights', None)
                   or source.get('ai_own_channel'))
        await pool.execute('UPDATE sources SET ai_own_channel=$2 WHERE id=$1', source['id'], own)
    queued = 0
    for post in posts:
        before_queued = queued
        raw_text = '\n'.join(m.message for m in post if getattr(m, 'message', None))
        if config and config.get('standardized_output'):
            if len(raw_text) > 8000:
                raise SourceTextTooLong('Original source text exceeds 8000 characters; checkpoint not advanced')
            text = raw_text or None
        else:
            text = raw_text.strip()[:8000] or None
        trusted = await restricted_posts.trusted_sender(client, peer, post[0],
            broadcast=bool(getattr(entity, 'broadcast', False)))
        reason = restricted_posts.drop_reason(text, trusted, any(expects_image(m) for m in post))
        if trusted and not text and getattr(post[0], 'sticker', None):
            text = 'Sticker'
        image = mime = None
        for message in post:
            image, mime = await image_of(client, message)
            if image:
                break
        if config and config.get('standardized_output') and any(expects_image(m) for m in post) and image is None:
            raise SourceImageUnavailable('Original source image is unavailable; checkpoint not advanced and nothing sent')
        last = max(m.id for m in post)
        async with pool.acquire() as conn:
            async with conn.transaction():
                if reason:
                    await restricted_posts.remember_drop(conn, source['id'], post[0].id, reason)
                elif (text or image) and config and config.get('standardized_output'):
                    from signalflex.ai_revisions import enqueue_source_revision
                    job, created = await enqueue_source_revision(conn, source_id=source['id'],
                        telegram_message_id=post[0].id, source_label=source['title'], text=text, image=image,
                        mime=mime, posted_at=post[0].date, own_channel=own is True,
                        edited_at=max((getattr(m, 'edit_date', None) for m in post if getattr(m, 'edit_date', None)), default=None),
                        standardized_output=True, source_message_ids=[m.id for m in post],
                        standardized_free_only=config.get('standardized_free_only', True),
                        standardized_connection_id=config.get('standardized_connection_id'))
                    if created:
                        await restricted_posts.annotate(conn, job['id'], trusted, post)
                    queued += created
                elif text or image:
                    await conn.execute('SELECT pg_advisory_xact_lock_shared(78241047)')
                    inserted = await conn.fetchval('''INSERT INTO ai_jobs(origin,authorized_confirmed,source_label,input_text,image,
                        image_mime,image_sha256,input_sha256,source_id,telegram_message_id,posted_at,own_channel)
                        VALUES('restricted_source',true,$1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT DO NOTHING RETURNING id''',
                        source['title'][:200], text, image, mime, hashlib.sha256(image).hexdigest() if image else None,
                        message_hash(source['id'], post[0].id), source['id'], post[0].id, post[0].date, own is True)
                    if inserted:
                        await restricted_posts.annotate(conn, inserted, trusted, post)
                    queued += inserted is not None
                await conn.execute('''UPDATE ai_source_checkpoints SET last_message_id=greatest(last_message_id,$2),updated_at=now()
                    WHERE source_id=$1''', source['id'], last)
        # The transaction is committed. Start AI now, before downloading the
        # next image or reconciling older edits; those can be slow network calls.
        if queued > before_queued and wake:
            wake()
    return queued + await poll_source_edits(pool, client, source)


async def poll_once(pool, clients, wake=None):
    from signalflex.ai_engine import ai_settings
    if await pool.fetchval("SELECT value FROM app_settings WHERE key='external_effects_suspended'") == 'true':
        return 0
    config = await ai_settings(pool)
    if not config['enabled']:
        return 0
    queued = 0
    for source in await enabled_sources(pool):
        client = clients.get(source['label'])
        if client is None:
            continue
        try:
            async with asyncio.timeout(60):
                queued += await poll_source(pool, client, source, config=config, wake=wake)
            await pool.execute("UPDATE alerts SET resolved_at=now() WHERE kind='ai_source_error' AND resolved_at IS NULL AND details->>'source_id'=$1",
                str(source['id']))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning('AI source %s read failed: %s at %s', source['id'], type(error).__name__, error_location(error))
            await pool.execute("""INSERT INTO alerts(kind,details) SELECT 'ai_source_error',jsonb_build_object('source_id',$1::text,'error_type',$2::text)
                WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='ai_source_error' AND resolved_at IS NULL AND details->>'source_id'=$1)""",
                str(source['id']), type(error).__name__)
    if queued and wake:
        wake()
    return queued


async def run_source_watcher(pool, clients, wake=None, *, interval=4):
    monitor = asyncio.create_task(restricted_posts.watch_health(pool))
    try:
        await _watch_sources(pool, clients, wake, interval)
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)


async def _watch_sources(pool, clients, wake, interval):
    """Runs inside the active runtime only (it holds the collector clients).

    A new post in an opted-in source wakes the watcher at once; the timed poll
    stays as the safety net for missed updates and settling albums."""
    from telethon import events
    hint = asyncio.Event()
    peers = set()
    hooked = {}

    async def on_new(event):
        if event.chat_id in peers:
            hint.set()

    while True:
        try:
            for client in list(clients.values()):
                if id(client) not in hooked:
                    client.add_event_handler(on_new, events.NewMessage())
                    hooked[id(client)] = client
            for key in [k for k, c in hooked.items() if c not in clients.values()]:
                hooked.pop(key)
            peers.clear()
            peers.update(int(s['telegram_peer_id']) for s in await enabled_sources(pool))
            hint.clear()
            await poll_once(pool, clients, wake)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # never stop the regular runtime
            log.warning('AI source watcher failed: %s', type(error).__name__)
        try:
            await asyncio.wait_for(hint.wait(), interval)
        except TimeoutError:
            pass
