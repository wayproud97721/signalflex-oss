"""Conservative field-level agreement, never a replacement trading strategy."""
from copy import deepcopy
from itertools import combinations
import re

from .ai_analysis import minutes
from .ai_extract import number, rule_parse, consistency
from . import signal_format

_ENTRY = {'entry_price', 'entry_zone_low', 'entry_zone_high'}
_FIELDS = _ENTRY | {'stop_loss', 'take_profits', 'zones', 'key_levels'}
_NOTE = 'Image-only prices rely on AI reading; verify them against the original image.'


def _norm(value):
    return ' '.join(str(value or '').casefold().split())


def _field(name):
    return re.split(r'[.\[\s(:—–]', str(name).strip(), maxsplit=1)[0]


def _level_doubts(item, issues):
    """None means all levels; indexed doubt only affects that exact value."""
    names = list(item.get('uncertain_fields') or [])
    for issue in issues:
        if issue.startswith('Unclear: '):
            names.extend(_unclear_names(item, issue))
        elif 'key_levels' in issue and issue != _NOTE:
            return None
    values = set()
    for name in names:
        if _field(name) != 'key_levels':
            continue
        match = re.fullmatch(r'key_levels\[(\d+)\]', name)
        levels = item.get('key_levels') or []
        if not match or int(match[1]) >= len(levels):
            return None
        value = number(levels[int(match[1])])
        if value is None:
            return None
        values.add(value)
    return values


def _unclear_names(item, issue):
    """Recover atomic model fields before parsing the rendered issue string.

    verify() joins uncertainty descriptions with commas, but the descriptions
    themselves can contain commas. Only recognize that exact generated string;
    other issue formats retain strict field-list parsing and fail closed.
    """
    names = sorted(set(item.get('uncertain_fields') or []))
    if names and issue == 'Unclear: ' + ', '.join(names) + '.':
        return names
    return issue.split(': ', 1)[1].rstrip('.').split(', ')


def _blocked(item, issues):
    blocked = set()
    names = list(item.get('uncertain_fields') or [])
    for issue in issues:
        if issue == _NOTE:
            continue
        if issue == 'No entry could be read.':
            blocked |= _ENTRY
            continue
        if issue.startswith('Chart ') and issue.endswith(' label is not independently identified.'):
            role = issue.split()[1]
            mapping = {'entry': _ENTRY, 'stop': {'stop_loss'}, 'target': {'take_profits'}}
            if role not in mapping:
                return None
            blocked |= mapping[role]
            continue
        if issue.startswith('Unclear: '):
            names.extend(_unclear_names(item, issue))
            continue
        if issue.startswith(('Source text and extracted facts conflict on: ',
                             'Two readings of the image disagree on: ')):
            names.extend(issue.split(': ', 1)[1].rstrip('.').split(', '))
            continue
        match = re.fullmatch(r'(\w+) .+ was not found in the post\.', issue)
        if match:
            names.append(match.group(1))
            continue
        # Unknown and numerical consistency failures must not be silently bypassed.
        return None
    for name in names:
        field = _field(name)
        # A waiting/zone chart need not give an order direction. That absence
        # cannot invalidate its independently identified demand/supply area.
        if (field == 'direction' and item.get('kind') in ('analysis', 'update')
                and item.get('direction') is None
                and item.get('entry_price') is None and item.get('entry_zone_low') is None
                and item.get('entry_zone_high') is None and item.get('stop_loss') is None
                and not item.get('take_profits')):
            continue
        if field not in _FIELDS:
            return None
        blocked.add(field)
    return blocked


def _evidence(item, price, roles):
    value = number(price)
    return value is not None and any(
        label.get('role') in roles and number(label.get('price')) == value
        and str(label.get('evidence') or '').strip()
        for label in item.get('chart_labels') or []
    )


def _essential_context(item):
    """Optional market/bias prose neither proves nor invalidates chart facts."""
    return tuple(_norm(item.get(f)) for f in
                 ('symbol', 'direction', 'kind', 'classification', 'order_type')), \
        minutes(str(item.get('timeframe') or '')) or _norm(item.get('timeframe'))


def _visual_zone_types(item, issues):
    """Recognize explicit zone semantics, never color or inferred boundaries."""
    if _blocked(item, issues) is None:
        return set()
    names = list(item.get('uncertain_fields') or [])
    for issue in issues:
        if issue.startswith('Unclear: '):
            names.extend(_unclear_names(item, issue))
        elif issue.startswith(('Source text and extracted facts conflict on: ',
                               'Two readings of the image disagree on: ')):
            names.extend(issue.split(': ', 1)[1].rstrip('.').split(', '))
    # Unreadable boundaries do not negate an identified demand/supply area.
    # Doubt about its label or the whole zone does negate that interpretation.
    for name in names:
        if _field(name) == 'zones' and not re.search(r'\.(?:low|high)(?:$|[\s:—–(])', name):
            return set()
    aliases = {
        'demand': 'demand', 'demand zone': 'demand', 'support': 'demand',
        'support zone': 'demand', 'support/demand': 'demand', 'demand/support': 'demand',
        'support/demand zone': 'demand', 'demand/support zone': 'demand',
        'supply': 'supply', 'supply zone': 'supply', 'resistance': 'supply',
        'resistance zone': 'supply', 'resistance/supply': 'supply', 'supply/resistance': 'supply',
        'resistance/supply zone': 'supply', 'supply/resistance zone': 'supply',
    }
    labels = [zone.get('label') for zone in item.get('zones') or []]
    labels.extend(item.get('zone_context') or [])
    return {aliases[label] for raw_label in labels
            if (label := re.sub(r'\s*/\s*', '/', _norm(raw_label))) in aliases}


def _label_completed(reading):
    """Repair a missing scalar from its own unambiguous observed role label."""
    family, original, original_issues = reading
    item, issues = deepcopy(original), list(original_issues)
    filled = False
    for field, role in [('entry_price', 'entry'), ('stop_loss', 'stop')]:
        if item.get(field) not in (None, ''):
            continue
        if field == 'entry_price' and any(item.get(f) not in (None, '')
                                           for f in ('entry_zone_low', 'entry_zone_high')):
            continue
        remaining = [i for i in issues if not (field == 'entry_price' and i == 'No entry could be read.')]
        blocked = _blocked(item, remaining)
        if blocked is None or field in blocked:
            continue
        labels = {number(l.get('price')): l.get('price') for l in item.get('chart_labels') or []
                  if l.get('role') == role and number(l.get('price')) is not None
                  and str(l.get('evidence') or '').strip()}
        if len(labels) == 1:
            item[field] = next(iter(labels.values()))
            issues = remaining
            filled = True
    if filled:
        if signal_format.classification(item) not in signal_format.UPDATE_CLASSES:
            issues.extend(consistency(item))
        issues.extend(signal_format.level_issues(item))
        issues = list(dict.fromkeys(issues))
    return family, item, issues


def corroborated_subset(readings, source_text=None):
    """Return agreed observed facts from two provider families, or None.

    Each reading is (family, cleaned_item, issues). Image role evidence is
    mandatory even when a number occurs in a caption. Raw prose is discarded.
    This helper always downgrades a new signal to analysis; it does not certify
    an executable trade. The caller owns the trusted internal marker.
    """
    readings = [_label_completed(reading) for reading in readings]
    best = None
    for (family_a, a, issues_a), (family_b, b, issues_b) in combinations(readings, 2):
        if not family_a or not family_b or _norm(family_a) == _norm(family_b):
            continue
        if not a.get('symbol') or _essential_context(a) != _essential_context(b):
            continue
        ba, bb = _blocked(a, issues_a), _blocked(b, issues_b)
        if ba is None or bb is None:
            continue
        blocked = ba | bb
        peers = [item for _, item, _ in readings
                 if _essential_context(item) == _essential_context(a)]
        # Explicit doubt in another same-context reading must not be erased by
        # selecting a more convenient agreeing pair. Mere missing values are
        # not a veto: the independent pair can still establish those fields.
        for _, peer, peer_issues in readings:
            if _essential_context(peer) != _essential_context(a):
                continue
            uncertain = list(peer.get('uncertain_fields') or [])
            for issue in peer_issues:
                if issue.startswith('Unclear: '):
                    uncertain.extend(_unclear_names(peer, issue))
            blocked.update(_field(name) for name in uncertain if _field(name) in _FIELDS)
        # Semantic text parsing, never mere number presence, can veto a price.
        parsed = rule_parse(source_text)[0] if source_text else None
        if parsed and any(parsed.get(f) and _norm(parsed[f]) != _norm(a.get(f))
                          for f in ('symbol', 'direction')):
            continue
        result = deepcopy(a)
        for field in _ENTRY | {'stop_loss', 'analysis', 'risk', 'visible_text', 'bias', 'headline'}:
            result[field] = None
        if _norm(a.get('market')) != _norm(b.get('market')):
            result['market'] = None
        for field in ('take_profits', 'zones', 'visual_zones', 'key_levels', 'support', 'resistance', 'chart_labels', 'uncertain_fields'):
            result[field] = []
        retained = []
        for field, roles in [('entry_price', {'entry'}), ('entry_zone_low', {'entry'}),
                             ('entry_zone_high', {'entry'}), ('stop_loss', {'stop'})]:
            value = number(a.get(field))
            if field in blocked or value is None or value != number(b.get(field)):
                continue
            if not all(_evidence(x, value, roles) for x in (a, b)):
                continue
            if any(number(x.get(field)) is not None and number(x[field]) != value
                   and _evidence(x, x[field], roles) for x in peers):
                continue
            if parsed and number(parsed.get(field)) is not None and number(parsed[field]) != value:
                continue
            result[field] = a[field]
            retained.append(field)
        # A zone must have both boundaries; never silently turn one into entry.
        if not all(result.get(f) is not None for f in ('entry_zone_low', 'entry_zone_high')):
            for field in ('entry_zone_low', 'entry_zone_high'):
                result[field] = None
                if field in retained:
                    retained.remove(field)
        ta = [number(v) for v in a.get('take_profits') or []]
        tb = [number(v) for v in b.get('take_profits') or []]
        text_targets = [number(v) for v in (parsed or {}).get('take_profits') or []]
        target_conflict = False
        for other in peers:
            other_targets = [number(v) for v in other.get('take_profits') or []]
            if (other_targets and None not in other_targets and other_targets != ta
                    and all(_evidence(other, v, {'target'}) for v in other_targets)):
                target_conflict = True
        if ('take_profits' not in blocked and ta and None not in ta and ta == tb
                and not target_conflict
                and (not text_targets or ta == text_targets)
                and all(_evidence(x, v, {'target'}) for x in (a, b) for v in ta)):
            result['take_profits'] = deepcopy(a['take_profits'])
            retained.append('take_profits')
        if 'zones' not in blocked:
            def key(z):
                return _norm(z.get('label')), number(z.get('low')), number(z.get('high'))
            bzones = {key(z) for z in b.get('zones') or []}
            for zone in a.get('zones') or []:
                label, low, high = key(zone)
                if not label or low is None or high is None or low > high or key(zone) not in bzones:
                    continue
                conflict = any(
                    _norm(z.get('label')) == label and any(
                        number(z.get(f)) is not None and number(z[f]) != boundary
                        and _evidence(other, z[f], {role})
                        for f, boundary, role in [('low', low, 'zone_low'), ('high', high, 'zone_high')])
                    for other in peers for z in other.get('zones') or [])
                if conflict:
                    continue
                if all(_evidence(x, low, {'zone_low'}) and _evidence(x, high, {'zone_high'}) for x in (a, b)):
                    result['zones'].append(deepcopy(zone))
            if result['zones']:
                retained.append('zones')
        # Preserve only qualitative zone meaning when its numbers are not
        # corroborated. This internal field cannot promote a zone into a trade.
        va, vb = _visual_zone_types(a, issues_a), _visual_zone_types(b, issues_b)
        if va and va == vb and not result['zones']:
            visual_conflict = False
            for _, peer, peer_issues in readings:
                if _essential_context(peer) != _essential_context(a):
                    continue
                types = _visual_zone_types(peer, peer_issues)
                if (_blocked(peer, peer_issues) is None
                        or ((peer.get('zones') or peer.get('zone_context')) and not types)
                        or (types and types != va)):
                    visual_conflict = True
                    break
            if not visual_conflict:
                result['visual_zones'] = sorted(va)
                retained.append('visual_zones')
        # Update/chart posts can mark a target or support/resistance without
        # issuing an order. Preserve such independently read levels as levels,
        # never promote them into TP, Entry, or a new BUY/SELL signal.
        level_doubts = [_level_doubts(peer, peer_issues) for _, peer, peer_issues in readings
                        if _essential_context(peer) == _essential_context(a)]
        if all(doubt is not None for doubt in level_doubts):
            def role_levels(item, role):
                return {number(v) for v in item.get('key_levels') or []
                        if number(v) is not None and _evidence(item, v, {role})}

            def observed_role_levels(item, role):
                return {number(label.get('price')) for label in item.get('chart_labels') or []
                        if label.get('role') == role and number(label.get('price')) is not None
                        and str(label.get('evidence') or '').strip()}

            accepted_levels = set()
            for role in ('target', 'support', 'resistance'):
                if role == 'target' and 'take_profits' in blocked:
                    continue
                levels_a, levels_b = role_levels(a, role), role_levels(b, role)
                if not levels_a or levels_a != levels_b:
                    continue
                # A later explicit same-role disagreement is not outvoted by
                # selecting an earlier pair. Missing evidence is not a veto.
                if any(observed_role_levels(peer, role) and observed_role_levels(peer, role) != levels_a
                       for peer in peers):
                    continue
                accepted_levels.update(value for value in levels_a
                    if not any(value in doubt for doubt in level_doubts)
                    and not any(_evidence(peer, value, {'current'}) for peer in peers))
            result['key_levels'] = list(dict.fromkeys(
                str(v) for v in a.get('key_levels') or [] if number(v) in accepted_levels))
            if result['key_levels']:
                retained.append('key_levels')
        if not retained:
            continue
        allowed = {number(result.get(f)) for f in _ENTRY | {'stop_loss'}}
        allowed.update(number(v) for v in result['take_profits'])
        allowed.update(number(v) for v in result['key_levels'])
        allowed.update(number(z[f]) for z in result['zones'] for f in ('low', 'high'))
        result['chart_labels'] = [deepcopy(l) for l in a.get('chart_labels') or []
                                  if l.get('role') != 'current' and number(l.get('price')) in allowed]
        if result.get('kind') == 'signal':
            result['kind'] = 'analysis'
            result['classification'] = 'UNVERIFIED SIGNAL'
        result['verification_status'] = 'partial'
        result['partial_fields'] = retained
        result['missing_fields'] = [f for f in ('entry_price', 'stop_loss', 'take_profits')
                                    if not result.get(f) and not (f == 'entry_price' and result.get('entry_zone_low'))]
        if best is None or len(retained) > len(best['partial_fields']):
            best = result
    return best
