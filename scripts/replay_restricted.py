"""Offline evaluation of checked facts. Only aggregate counts are printed.

Run python -m scripts.replay_restricted for the repository's synthetic fixtures.
For private evaluation pass a directory containing one JSON object per input:
{"source_text": "...", "image": true, "expected": {"kind": "...", ...},
 "readings": [{"provider": "openrouter", "model": "family/model:free", "reading": {...}}, ...]}.
Use independent human labels in expected. Only explicitly scored fields count.
Use explicit null or [] for a fact that must not appear. No network or database.
"""
import argparse
import json
from pathlib import Path

from signalflex import ai_analysis, ai_review_route, restricted_posts
from signalflex.ai_partial_facts import corroborated_subset

FIELDS = ('kind', 'symbol', 'direction', 'timeframe', 'order_type', 'entry_price', 'entry_zone_low',
          'entry_zone_high', 'stop_loss', 'take_profits', 'zones', 'key_levels')

# Manually transcribed from the synthetic inputs, not calculated from model output.
LABELS = {
    'text_only': dict(kind='signal', symbol='EURUSD', direction='BUY', timeframe='M15',
                      entry_price='1.1000', stop_loss='1.0980', take_profits=['1.1040']),
    'entry_zone': dict(kind='signal', symbol='XAUUSD', direction='SELL', timeframe='H1', order_type='limit',
                       entry_zone_low='2400', entry_zone_high='2402', stop_loss='2405', take_profits=['2394']),
    'multiple_targets': dict(kind='signal', symbol='GBPUSD', direction='BUY', order_type='stop',
                             entry_price='1.2510', stop_loss='1.2500', take_profits=['1.2515', '1.2520', '1.2535']),
    'chart_only': dict(kind='signal', symbol='XAUUSD', direction='SELL', timeframe='M5',
                       entry_price='2400.50', stop_loss='2402.00', take_profits=['2399.00']),
    'close_update': dict(kind='update', symbol='EURUSD'),
    'chatter': dict(kind='other', symbol=None, direction=None),
    'unclear': dict(kind='update', symbol='GBPUSD', stop_loss=None),
}


def checked(sample):
    text, image = sample.get('source_text'), bool(sample.get('image'))
    readings = []
    for result in sample['readings']:
        if not restricted_posts.free_openrouter(result):
            raise ValueError('Only recorded free OpenRouter readings are eligible')
        item = ai_analysis.clean(result['reading'], source_text=text)
        issues = ai_analysis.verify(item, source_text=text, image=image, standardized=True)
        if image:
            issues += ai_review_route.label_issues(item, text)
        family = result['model'].split('/')[0].lower()
        for other, first, doubts in readings:
            if family != other and ai_review_route.corroborated(first, item, doubts, issues):
                return ai_review_route.agreed_signal(first, item)
        readings.append((family, item, issues))
    if not readings or (image and len(readings) < 2):
        return {}
    _, item, issues = min(readings, key=lambda row: len(row[2]))
    if image and issues:
        partial = corroborated_subset(readings, source_text=text)
        if partial:
            return partial
    return ai_review_route.safe_reading(item, issues)


def score(samples):
    totals = {field: {'correct': 0, 'held': 0, 'wrong': 0} for field in FIELDS}
    for sample in samples:
        actual = checked(sample)
        if not sample.get('expected') or set(sample['expected']) - set(FIELDS):
            raise ValueError('Missing or unsupported evaluation labels')
        for field, expected in sample['expected'].items():
            value = actual.get(field)
            if value in (None, []):
                verdict = 'held'
            elif value == expected:
                verdict = 'correct'
            else:
                verdict = 'wrong'
            totals[field][verdict] += 1
    return totals


def samples(directory=None):
    if directory is None:
        root = Path(__file__).resolve().parents[1] / 'tests' / 'golden' / 'owner_signals'
        for name, labels in LABELS.items():
            case = json.loads((root / (name + '.json')).read_text('utf8'))
            image = name == 'chart_only'
            yield dict(source_text=case['source_text'], image=image, expected=labels,
                       readings=[dict(provider='openrouter', model=family + '/fixture:free', reading=case['reading'])
                                 for family in (['first', 'second'] if image else ['first'])])
    else:
        files = sorted(directory.glob('*.json'))
        if not files:
            raise ValueError('No labeled inputs')
        for path in files:
            yield json.loads(path.read_text('utf8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', nargs='?', type=Path)
    args = parser.parse_args()
    try:
        totals = score(samples(args.directory))
    except (ValueError, TypeError, KeyError, AttributeError, OSError):
        parser.error('Invalid or missing offline reading or label. No private input was printed.')
    print('Recorded inputs' if args.directory else 'Synthetic fixtures only. No live model calls.')
    print(json.dumps(totals, indent=2))
    return int(any(v['wrong'] for v in totals.values()))


if __name__ == '__main__':
    raise SystemExit(main())
