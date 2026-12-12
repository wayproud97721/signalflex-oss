from copy import deepcopy

from signalflex.ai_entry_recheck import apply, eligible


def sample():
    return dict(kind='signal', classification='NEW BUY SIGNAL', direction='BUY',
                entry_price=None, stop_loss='3629.11', take_profits=['3640.09'],
                uncertain_fields=['entry_price', 'take_profits'], chart_labels=[
                    dict(role='entry', price='3632.77', evidence='Grey shared boundary'),
                    dict(role='current', price='3632.87', evidence='Live countdown')])


def response():
    return dict(entry_price='3632.77', current_price='3632.87', entry_legible=True,
                distinct_from_current=True, evidence='Separate shared boundary and quote tags')


def test_positive_recheck_removes_only_entry_uncertainty_and_preserves_provenance():
    item = sample()
    original = deepcopy(item)
    result = apply(item, response())
    assert result['entry_price'] == '3632.77'
    assert result['uncertain_fields'] == ['take_profits']
    assert result['stop_loss'] == item['stop_loss'] and result['take_profits'] == item['take_profits']
    assert result['entry_recheck']['original_uncertain_fields'] == ['entry_price', 'take_profits']
    assert result['entry_recheck']['response'] == response() and item == original


def test_false_nonboolean_flags_and_empty_evidence_rejected():
    for field, value in [('entry_legible', False), ('entry_legible', 1),
                         ('distinct_from_current', False), ('distinct_from_current', 'true'),
                         ('evidence', '')]:
        answer = response()
        answer[field] = value
        assert apply(sample(), answer) is None


def test_mismatching_entry_quote_and_existing_price_rejected():
    for field, value in [('entry_price', '3632.87'), ('entry_price', None),
                         ('current_price', '3632.77'), ('current_price', '9999'),
                         ('current_price', None)]:
        answer = response()
        answer[field] = value
        assert apply(sample(), answer) is None
    item = sample()
    item['entry_price'] = '3632.87'
    assert apply(item, response()) is None


def test_multiple_entry_labels_or_current_role_at_entry_rejected():
    item = sample()
    item['chart_labels'].append(dict(role='entry', price='3632.78', evidence='Other tag'))
    assert not eligible(item) and apply(item, response()) is None
    item = sample()
    item['chart_labels'][1]['price'] = '3632.77'
    assert apply(item, response()) is None


def test_updates_ranges_and_already_certain_entry_are_ineligible():
    for changes in [dict(kind='update'), dict(classification='STOP LOSS UPDATE'),
                    dict(entry_zone_low='3632', entry_zone_high='3633'),
                    dict(entry_price='3632.77', uncertain_fields=[])]:
        item = sample()
        item.update(changes)
        assert not eligible(item) and apply(item, response()) is None


def test_existing_matching_price_precision_preserved():
    item = sample()
    item['entry_price'] = '3632.770'
    assert apply(item, response())['entry_price'] == '3632.770'


def test_annotated_entry_uncertainty_resolves_without_removing_other_fields():
    item = sample()
    item['entry_price'] = '3632.77'
    reason = 'entry_price — grey tag reads 3632.77 but overlaps the current quote'
    other = ['entry_zone_low — unclear boundary', 'take_profits[0] — label unreadable']
    item['uncertain_fields'] = [reason, *other]
    assert eligible(item)
    result = apply(item, response())
    assert result['uncertain_fields'] == other
    assert result['entry_recheck']['original_uncertain_fields'] == [reason, *other]


def test_entry_zone_uncertainty_does_not_make_present_entry_eligible():
    item = sample()
    item.update(entry_price='3632.77', uncertain_fields=['entry_zone_low — unclear'])
    assert not eligible(item)
