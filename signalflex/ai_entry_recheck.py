"""A bounded visual recheck of an already observed entry label, not extraction."""
from copy import deepcopy
import re

from .ai_extract import number
from . import signal_format

SCHEMA = {'type': 'OBJECT', 'properties': {
    'entry_price': {'type': 'STRING', 'nullable': True},
    'current_price': {'type': 'STRING', 'nullable': True},
    'entry_legible': {'type': 'BOOLEAN'},
    'distinct_from_current': {'type': 'BOOLEAN'},
    'evidence': {'type': 'STRING'},
}, 'required': ['entry_price', 'current_price', 'entry_legible', 'distinct_from_current', 'evidence']}

PROMPT = '''Inspect the entire attached original chart independently. Read only the
explicit entry boundary price and the separate live/current quote. A current
quote, countdown, axis tick, zone edge or candle is not itself an entry label.
For a risk/reward drawing, identify the shared entry boundary of the risk and
reward areas and its own price tag. Do not infer digits hidden by overlapping
labels. Return null when unreadable or absent. Set entry_legible true only when
the complete entry price is clearly readable, and distinct_from_current true
only when the visual evidence distinguishes the entry tag from the live quote.
Explain the observed tag locations and distinguishing features briefly in
evidence. Do not infer any stop loss, target, direction or new price.
TradingView position-tool price tags appear on the RIGHT PRICE AXIS outside the
shaded rectangle: upper/lower colored tags belong to reward/risk endpoints and
its neutral grey tag belongs to their shared Entry boundary. Attached tool tags
are not ordinary axis ticks. A neighboring live quote has its own countdown.
Label collision avoidance can vertically offset adjacent tags; proximity alone
does not make a tool tag a bid quote or unreadable. Trace the risk/reward tool
and identify its own attached tag. Read displayed digits; never calculate Entry
from distances or RR, and never assume a grey tag is Entry without that tool relationship.
Return all five keys: entry_price, current_price, entry_legible,
distinct_from_current, evidence. In current_price copy the exact visible
countdown/live quote digits (or null if absent); it must be a separate JSON
field, not only mentioned in evidence.'''


def _entries(item):
    return {number(label.get('price')) for label in item.get('chart_labels') or []
            if label.get('role') == 'entry' and number(label.get('price')) is not None
            and str(label.get('evidence') or '').strip()}


def _field(value):
    return re.split(r'[.\[\s(:—–]', str(value).strip(), maxsplit=1)[0]


def eligible(item):
    if item.get('kind') != 'signal' or signal_format.classification(item) in signal_format.UPDATE_CLASSES:
        return False
    if any(item.get(field) not in (None, '') for field in ('entry_zone_low', 'entry_zone_high')):
        return False
    if len(_entries(item)) != 1:
        return False
    return any(_field(f) == 'entry_price' for f in item.get('uncertain_fields') or []) or item.get('entry_price') in (None, '')


def apply(item, response):
    """Clear only Entry doubt after a matching independent visual observation.

    Caller must run all ordinary verification again and require cross-provider
    agreement. This function never marks the overall item verified.
    """
    if not eligible(item) or not isinstance(response, dict):
        return None
    if response.get('entry_legible') is not True or response.get('distinct_from_current') is not True:
        return None
    if not isinstance(response.get('entry_price'), str):
        return None
    entry = number(response['entry_price'])
    if entry is None or entry != next(iter(_entries(item))):
        return None
    existing = item.get('entry_price')
    if existing not in (None, '') and number(existing) != entry:
        return None
    evidence = response.get('evidence')
    if not isinstance(evidence, str) or not evidence.strip():
        return None
    current_raw = response.get('current_price')
    if current_raw is not None and not isinstance(current_raw, str):
        return None
    current = number(current_raw)
    if current_raw is not None and current is None:
        return None
    quotes = {number(label.get('price')) for label in item.get('chart_labels') or []
              if label.get('role') == 'current' and number(label.get('price')) is not None}
    if current == entry or entry in quotes:
        return None
    if quotes and (len(quotes) != 1 or current not in quotes):
        return None
    result = deepcopy(item)
    result['entry_price'] = existing if existing not in (None, '') else response['entry_price']
    result['uncertain_fields'] = [f for f in item.get('uncertain_fields') or [] if _field(f) != 'entry_price']
    result['entry_recheck'] = {
        'original_uncertain_fields': deepcopy(item.get('uncertain_fields') or []),
        'response': {key: deepcopy(response.get(key)) for key in SCHEMA['required']},
    }
    return result
