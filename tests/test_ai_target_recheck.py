from copy import deepcopy
from signalflex import ai_target_recheck as check


def fixture():
    item = dict(kind='signal', stop_loss='3628.40', take_profits=['3642.78'],
        uncertain_fields=['take_profits — confused with live price', 'zones.low'],
        chart_labels=[dict(role='current', price='3633.54', evidence='countdown')])
    peer = dict(item, chart_labels=[dict(role=r, price=p, evidence='boundary')
                 for r, p in [('stop', '3628.40'), ('target', '3642.78')]])
    response = dict(stop_loss='3628.40', take_profits=['3642.78'], current_price='3633.54',
        stop_legible=True, targets_legible=True, distinct_from_current=True,
        evidence='Separate reward/risk boundary tags and live countdown quote')
    return item, peer, response


def test_exact_role_reread_preserves_prices_and_only_resolves_named_fields():
    item, peer, response = fixture()
    result = check.apply(item, response, [peer])
    assert result['stop_loss'] == '3628.40' and result['take_profits'] == ['3642.78']
    assert result['uncertain_fields'] == ['zones.low']
    assert check.supported(result, 'stop_loss') and check.supported(result, 'take_profits')
    assert item['uncertain_fields'][0].startswith('take_profits')


def test_quote_mismatch_or_unknown_peer_cannot_verify_prices():
    item, peer, response = fixture()
    assert check.apply(item, dict(response, current_price='3642.78'), [peer]) is None
    assert check.apply(item, dict(response, current_price=None), [peer]) is None
    assert check.apply(item, response, []) is None
    assert check.apply(item, dict(response, distinct_from_current='true'), [peer]) is None
    assert check.apply(item, dict(response, evidence=''), [peer]) is None


def test_conflicting_or_reordered_targets_never_overwrite_existing_values():
    item, peer, response = fixture()
    result = check.apply(item, dict(response, take_profits=['3642.79']), [peer])
    assert result['take_profits'] == ['3642.78']
    assert any(f.startswith('take_profits') for f in result['uncertain_fields'])
    item['take_profits'] = peer['take_profits'] = ['3642.78', '3645.00']
    peer['chart_labels'].append(dict(role='target', price='3645.00', evidence='TP2'))
    result = check.apply(item, dict(response, take_profits=['3645.00', '3642.78']), [peer])
    assert result['take_profits'] == ['3642.78', '3645.00']
    assert any(f.startswith('take_profits') for f in result['uncertain_fields'])


def test_missing_stop_not_invented_and_true_target_can_be_resolved_alone():
    item, peer, response = fixture()
    item['stop_loss'] = None
    result = check.apply(item, response, [peer])
    assert result['stop_loss'] is None
    assert result['target_recheck']['resolved_fields'] == ['take_profits']


def test_other_provider_quote_collision_blocks_target_resolution():
    item, peer, response = fixture()
    peer['chart_labels'].append(dict(role='current', price='3642.78', evidence='Quote label'))
    result = check.apply(item, response, [peer])
    assert result['target_recheck']['resolved_fields'] == ['stop_loss']
    assert any(f.startswith('take_profits') for f in result['uncertain_fields'])
    assert not check.supported(result, 'take_profits')
