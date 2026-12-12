"""Blind, bounded stop/target tag reread; never infer missing prices."""
from copy import deepcopy
from .ai_extract import number
from .ai_entry_recheck import _field

SCHEMA = {'type': 'OBJECT', 'properties': {
    'stop_loss': {'type': 'STRING', 'nullable': True},
    'take_profits': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
    'current_price': {'type': 'STRING', 'nullable': True},
    'stop_legible': {'type': 'BOOLEAN'},
    'targets_legible': {'type': 'BOOLEAN'},
    'distinct_from_current': {'type': 'BOOLEAN'},
    'evidence': {'type': 'STRING'},
}, 'required': ['stop_loss', 'take_profits', 'current_price', 'stop_legible',
                'targets_legible', 'distinct_from_current', 'evidence']}

PROMPT = '''Read the attached entire chart independently. Return all seven JSON keys:
stop_loss, take_profits (all targets in order), current_price, stop_legible,
targets_legible, distinct_from_current, evidence. Read exact printed digits only.
All price fields MUST be quoted JSON strings, including each take_profits item.
Trace the position tool: risk endpoint is SL, reward endpoint is TP; the shared
boundary is Entry. Reward can be above OR below Entry. A green reward endpoint
tag is NOT the live price merely because it is green. The separate live quote
typically has a countdown and a dotted line through the most recent candle.
Identify each tag by its relationship to the drawing, not color alone. Read
current_price into its own JSON field. Explain the stop, target and live quote
tag locations briefly. Do not infer values from axis ticks, candles, distances,
RR ratios or colored zone bounds. Return null/[] and false when absent, hidden,
unreadable or genuinely overlapping. Never put the shared Entry boundary or an
interior reward-distance/RR label in take_profits. Only independently printed
target endpoint tags belong there. Do not create a new setup or new levels.'''


def supported(item, field):
    role = 'stop' if field == 'stop_loss' else 'target'
    values = [item.get(field)] if field == 'stop_loss' else item.get(field) or []
    return bool(values) and all(number(v) is not None and any(
        l.get('role') == role and number(l.get('price')) == number(v)
        and str(l.get('evidence') or '').strip() for l in item.get('chart_labels') or []) for v in values)


def eligible(item, issues):
    if item.get('kind') != 'signal' or item.get('entry_price') in (None, ''):
        return False
    fields = {_field(f) for f in item.get('uncertain_fields') or []}
    return bool(fields & {'stop_loss', 'take_profits'}) or any(
        i in ('Chart stop label is not independently identified.',
              'Chart target label is not independently identified.') for i in issues)


def apply(item, response, peers):
    if not isinstance(response, dict) or response.get('distinct_from_current') is not True:
        return None
    if not all(key in response for key in SCHEMA['required']):
        return None
    evidence = response.get('evidence')
    if not isinstance(evidence, str) or not evidence.strip():
        return None
    raw_quote = response.get('current_price')
    if raw_quote is not None and (not isinstance(raw_quote, str) or number(raw_quote) is None):
        return None
    quote = number(raw_quote)
    peer_quotes = {number(label.get('price')) for peer in peers
                   for label in peer.get('chart_labels') or []
                   if label.get('role') == 'current' and number(label.get('price')) is not None}
    quotes = {number(l.get('price')) for l in item.get('chart_labels') or []
              if l.get('role') == 'current' and number(l.get('price')) is not None}
    if quotes and (len(quotes) != 1 or quote not in quotes):
        return None
    result, resolved = deepcopy(item), []
    for field, flag, role in [('stop_loss', 'stop_legible', 'stop'),
                              ('take_profits', 'targets_legible', 'target')]:
        if response.get(flag) is not True:
            continue
        old = [item.get(field)] if field == 'stop_loss' else item.get(field) or []
        new = [response.get(field)] if field == 'stop_loss' else response.get(field)
        if not isinstance(new, list) or not old or len(old) != len(new):
            continue
        if not all(isinstance(v, str) and number(v) is not None for v in new):
            continue
        nums = [number(v) for v in new]
        if nums != [number(v) for v in old] or any(v == quote or v in quotes or v in peer_quotes for v in nums):
            continue
        if not any(supported(p, field) and nums == [number(v) for v in
                   ([p.get(field)] if field == 'stop_loss' else p.get(field) or [])] for p in peers):
            continue
        result['chart_labels'] = [l for l in result.get('chart_labels') or [] if l.get('role') != role]
        result['chart_labels'] += [{'role': role, 'price': v, 'evidence': evidence[:500]} for v in new]
        resolved.append(field)
    if not resolved:
        return None
    result['uncertain_fields'] = [f for f in item.get('uncertain_fields') or [] if _field(f) not in resolved]
    result['target_recheck'] = {'resolved_fields': resolved,
        'original_uncertain_fields': deepcopy(item.get('uncertain_fields') or [])}
    return result
