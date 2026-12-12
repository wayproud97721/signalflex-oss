"""Resolve literal trade labels per role and ordinal, without interpolating prices."""
from . import ai_analysis, signal_format
from .ai_extract import annotations, interval, number, rule_parse

_ZONE = ('entry_zone_low', 'entry_zone_high')


def _levels(data):
    """A role and its source index together identify one level."""
    result = {}
    for field in (*_ZONE, 'stop_loss'):
        if data.get(field):
            result[field, 1] = data[field]
    for key, numbers in [('entry_prices', 'entry_numbers'), ('take_profits', 'take_profit_numbers')]:
        values = data.get(key) or []
        if key == 'entry_prices' and not values and data.get('entry_price'):
            values = [data['entry_price']]
        indices = data.get(numbers) or range(1, len(values) + 1)
        for i, value in zip(indices, values):
            result[key, i] = value
    return result


def _literal(data):
    parsed, _ = rule_parse(data or '')
    return parsed, _levels(parsed)


def _side_check(levels, direction, disputed):
    """Never sort or repair targets. Keep the ordinal of every surviving price."""
    if direction not in ('BUY', 'SELL'):
        return
    sign = 1 if direction == 'BUY' else -1
    entries = [sign * number(v) for (key, _), v in levels.items()
               if key in (*_ZONE, 'entry_prices')]
    stop = ('stop_loss', 1)
    if entries and stop in levels and sign * number(levels[stop]) >= min(entries):
        disputed.add(stop)
    targets = []
    for k in sorted(levels):
        if k[0] != 'take_profits':
            continue
        value = sign * number(levels[k])
        if entries and value <= max(entries):
            disputed.add(k)
        else:
            targets.append((k, value))
    for (i, a), (j, b) in zip(targets, targets[1:]):
        if b < a:
            disputed.update((i, j))


def _assign(result, values):
    for field in (*_ZONE, 'stop_loss'):
        result[field] = values.get((field, 1))
    for key, numbers in [('entry_prices', 'entry_numbers'), ('take_profits', 'take_profit_numbers')]:
        indices = sorted(i for field, i in values if field == key)
        result[numbers] = indices
        result[key] = [values[key, i] for i in indices]
    result['entry_price'] = None
    if len(result['entry_prices']) == 1:
        result['entry_price'] = result['entry_prices'].pop()


def resolve_levels(item, issues, text, readings=()):
    """Use the original text directly. Image evidence requires two actual calls.

    A chart's transcribed label owns its role, even if that model placed the
    value in the wrong JSON field. Plain axes and unlabelled ticks cannot vote.
    Legacy position-tool and qualitative area checks have their own validator.
    """
    if item.get('kind') not in ('signal', 'analysis'):
        return item, issues
    source, written = _literal(text)
    peers = [row for _, row, _ in readings]
    observed = [_literal(row.get('visible_text')) for row in peers]
    keys = set(written).union(*(levels for _, levels in observed))
    if not keys:
        if not peers and _levels(item):
            return item, list(issues) or ['No trade levels were explicitly labelled.']
        return item, issues
    if any(row.get('kind') in ('news', 'other', 'update')
           or row.get('classification') in signal_format.UPDATE_CLASSES for row in [item, *peers]):
        return item, list(issues) or ['Trade context differs between readings.']
    rules = [source, *(parsed for parsed, _ in observed)]
    result = dict(item, analysis='', risk=None, headline=None, chart_labels=[],
                  zones=[], key_levels=[], uncertain_fields=[], _verified_levels=True)
    disputed = set()
    for field in ('symbol', 'direction', 'order_type', 'timeframe'):
        explicit = source.get(field)
        votes = [parsed.get(field) or row.get(field) for (parsed, _), row in zip(observed, peers)]
        if any(field in rule.get('uncertain_fields', ()) for rule in rules):
            if field in ('symbol', 'direction'):
                return item, ['Conflicting trade context in the original post.']
            disputed.add((field, 1))
            result[field] = None
            continue
        if field == 'timeframe':
            votes = [interval(v) if v else None for v in votes]
        context = {v for v in [explicit, *(votes if peers else [item.get(field)])] if v}
        if field in ('symbol', 'direction') and len(context) > 1:
            return item, ['Conflicting trade context in the original post.']
        result[field] = explicit or (votes[0] if len(votes) >= 2 and len(set(votes)) == 1 else None)
        if not peers and not result[field] and field == 'symbol' and item.get(field) and item[field] in (text or '').upper():
            result[field] = item[field]
        if len(context) > 1:
            result[field] = None
            disputed.add((field, 1))

    # JSON can contradict an explicit text value. Do not let a missing value,
    # a list index or a model that omitted an earlier target erase the rest.
    if not peers:
        for key, price in _levels(item).items():
            if key not in written or number(written[key]) == number(price):
                continue
            if key[0] == 'entry_prices' and number(price) in source.get('entry_numbers', ()):
                continue
            if any(k[0] == key[0] and number(v) == number(price) for k, v in written.items()):
                continue
            disputed.add(key)
    current = {number(mark['price']) for row in peers for mark in row.get('chart_labels') or []
               if mark['role'] == 'current'}
    marks, _ = annotations(text)
    chart_marks = []
    for row in peers:
        extra, quotes = annotations(row.get('visible_text'))
        chart_marks.append(extra)
        current.update(quotes)
    accepted = {}
    for key in keys:
        field, index = key
        seen = [levels[key] for _, levels in observed if key in levels]
        values = {number(v) for v in seen}
        if key in written:
            values.add(number(written[key]))
        if (len(values) != 1 or None in values
                or any(field in rule.get('uncertain_fields', ())
                       and index in (rule.get('conflicting_levels', {}).get(field) or [index])
                       for rule in rules)):
            disputed.add(key)
        elif key in written:
            accepted[key] = written[key]
        elif len(seen) >= 2 and not (current & values) and result['direction']:
            accepted[key] = seen[0]
        else:
            disputed.add(key)
    for key in disputed:
        accepted.pop(key, None)
    # A partial zone is never reinterpreted as a scalar price.
    if any((k, 1) not in accepted for k in _ZONE):
        for field in _ZONE:
            if accepted.pop((field, 1), None):
                disputed.add((field, 1))
    _side_check(accepted, result['direction'], disputed)
    for key in disputed:
        accepted.pop(key, None)
    # Missing or misplaced JSON fields can be repaired by literal labels.
    # Unsupported extra prices, however, must never pass silently.
    valid_prices = {number(v) for v in accepted.values()}
    for row in peers or [item]:
        for key, price in _levels(row).items():
            if key not in keys and number(price) not in valid_prices:
                # A model may have mistaken a numbered entry's index for its price.
                if key[0] == 'entry_prices' and any(k[0] == 'entry_prices' for k in keys):
                    continue
                disputed.add(key)
    for rule in rules:
        for field in rule.get('uncertain_fields') or []:
            disputed.add((field, 1))
    _assign(result, accepted)
    # Do not let an optional annotation reintroduce a disputed trade price.
    excluded = current | {number(v) for levels in [written, *(m for _, m in observed)]
                          for v in levels.values()}
    from_chart = False
    if len(chart_marks) >= 2:
        for key, bounds in chart_marks[0].items():
            if key not in marks and all(key in other for other in chart_marks[1:]) and not excluded.intersection(key[1:]):
                marks[key] = bounds
                from_chart = True
    for (label, a, b), (low, high) in marks.items():
        if a in excluded or b in excluded:
            continue
        if label.startswith('KEY'):
            result['key_levels'].append(low)
        else:
            result['zones'].append(dict(label=label if label == 'FVG' else label.title(), low=low, high=high))
    if from_chart or set(accepted) - set(written):
        result['_chart_levels'] = True
    waits = [ai_analysis.waiting_instruction(row.get('visible_text')) for row in peers]
    if len(waits) >= 2 and waits[0] and len(set(waits)) == 1:
        result['_chart_wait'] = waits[0]
    entry = result['entry_price'] or result['entry_prices'] or result['entry_zone_low']
    if not result['symbol'] or not result['direction']:
        disputed.add(('context', 1))
    complete = entry and result['symbol'] and result['direction'] and (
        result['stop_loss'] or result['take_profits'])
    result['kind'] = 'signal' if complete else 'analysis'
    result['classification'] = None
    result['classification'] = signal_format.classification(result, source_text=text)
    if result['classification'] in signal_format.UPDATE_CLASSES:
        return item, issues
    if result['classification'] == 'GENERAL MESSAGE':
        result['kind'] = 'analysis'
    return result, (['Unclear: ' + ', '.join(sorted({f for f, _ in disputed})) + '.'] if disputed else [])
