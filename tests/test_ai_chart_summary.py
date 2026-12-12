import pytest

from signalflex.ai_chart_summary import headline, summarize


def signal(**values):
    return dict(kind='signal', direction='BUY', entry_price='3632.77',
                stop_loss='3629.11', take_profits=['3640.09'], **values)


def test_verified_buy_explains_geometry_without_repeating_prices():
    result = summarize(signal(current_price='3632.87'))
    assert 'Entry-এর নিচে SL এবং ওপরে লক্ষ্য' in result
    assert '3632' not in result


def test_sell_geometry():
    item = signal()
    item.update(direction='SELL', stop_loss='3640.09', take_profits=['3629.11'])
    assert 'Entry-এর ওপরে SL এবং নিচে লক্ষ্য' in summarize(item)


@pytest.mark.parametrize('entry,stop,targets,expected', [
    (None, '3629.11', ['3640.09'], 'SL ও লক্ষ্য চিহ্নিত আছে, কিন্তু Entry স্পষ্ট নয়'),
    ('3632.77', None, ['3640.09'], 'SL স্পষ্ট নয়'),
    ('3632.77', '3629.11', [], 'TP স্পষ্ট নয়'),
    ('3632.77', None, [], 'SL ও TP স্পষ্ট নয়'),
])
def test_partial_facts_survive(entry, stop, targets, expected):
    item = signal()
    item.update(entry_price=entry, stop_loss=stop, take_profits=targets)
    assert expected in summarize(item)


def test_zone_not_promoted_to_order():
    item = {'kind': 'analysis', 'zones': [{'label': 'demand', 'low': '3666.13', 'high': '3669.06'}]}
    result = summarize(item)
    assert 'BUY সম্ভাবনা' in result and 'নিশ্চিত Entry বা SL নয়' in result
    assert '3666' not in result


@pytest.mark.parametrize('zone,direction', [('demand', 'BUY'), ('supply', 'SELL')])
def test_verified_unpriced_zone_has_clear_bangla_interpretation(zone, direction):
    item = {'kind': 'analysis', '_verified_partial': True, 'visual_zones': [zone]}
    assert direction in headline(item) and direction in summarize(item)
    assert 'নির্দিষ্ট Entry, SL বা TP দেওয়া নেই' in summarize(item)
    assert not any(c.isdigit() for c in summarize(item))
    assert summarize(dict(item, _verified_partial=False)) == ''


def test_verified_unpriced_zone_update_remains_update():
    item = {'kind': 'update', '_verified_partial': True, 'visual_zones': ['demand']}
    assert 'ডিমান্ড জোনের আপডেট' in summarize(item)
    assert 'নতুন এন্ট্রির নির্দেশ নয়' in summarize(item)


def test_unpriced_zone_labels_survive_cleaning_without_trusted_marker():
    from signalflex.ai_analysis import clean, SCHEMA
    item = clean({'kind': 'analysis', 'zones': [{'label': 'Demand Zone', 'low': None, 'high': None}],
                  'zone_context': ['supply'], 'visual_zones': ['supply'], '_verified_partial': True})
    assert item['zone_context'] == ['Demand Zone'] and item['zones'] == []
    assert 'visual_zones' not in item and '_verified_partial' not in item
    assert SCHEMA['properties']['zones']['items']['properties']['low']['nullable'] is True


def test_update_overrides_signal_and_does_not_claim_target_hit():
    item = signal(classification='SIGNAL UPDATE')
    assert 'নতুন এন্ট্রির নির্দেশ নয়' in summarize(item)
    assert headline(item) == 'ট্রেড আপডেট'


@pytest.mark.parametrize('classification', ['STOP LOSS UPDATE', 'BREAK EVEN UPDATE', 'SIGNAL CANCELLED', 'TRADE CLOSED'])
def test_updates_are_not_new_signals(classification):
    assert 'নতুন' in summarize(signal(classification=classification))


def test_invalid_geometry_cannot_be_described_as_valid():
    item = signal()
    item['stop_loss'] = '3640'
    assert 'মিলছে না' in summarize(item)


def test_entry_zone_uses_both_boundaries():
    item = signal(entry_zone_low='3631', entry_zone_high='3634')
    item['take_profits'] = ['3633']
    assert 'মিলছে না' in summarize(item)


@pytest.mark.parametrize('item', [None, {}, {'kind': 'other', 'analysis': 'pizza'}, {'kind': 'analysis', 'zones': [None, {'low': 'NaN', 'high': '1'}]}])
def test_no_invention_from_missing_facts(item):
    assert summarize(item) == ''


def test_untrusted_analysis_and_current_quote_not_used():
    assert summarize({'kind': 'analysis', 'analysis': 'BUY 9999', 'current_price': '9999'}) == ''
