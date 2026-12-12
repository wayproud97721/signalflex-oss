from copy import deepcopy

from signalflex.ai_partial_facts import corroborated_subset


NOTE = 'Image-only prices rely on AI reading; verify them against the original image.'


def qualitative_zone(label='demand zone'):
    item = reading()
    item.update(kind='analysis', classification='GENERAL MESSAGE', direction=None,
                entry_price=None, stop_loss=None, take_profits=[], chart_labels=[],
                zones=[dict(label=label, low='3666.13', high='3669.06')],
                uncertain_fields=['zones.low', 'zones.high'])
    return item


def test_visual_zone_semantics_survive_unverified_bounds_without_prices():
    a, b = qualitative_zone(), qualitative_zone('support / demand')
    b['zones'][0].update(low='3666.00', high='3669.00')
    result = corroborated_subset(pair(a, b))
    assert result['visual_zones'] == ['demand']
    assert result['partial_fields'] == ['visual_zones']
    assert result['zones'] == [] and result['key_levels'] == []
    assert result['entry_price'] is None and result['stop_loss'] is None
    assert result['take_profits'] == [] and result['chart_labels'] == []
    assert result['kind'] == 'analysis' and result['direction'] is None


def test_visual_zone_requires_semantics_not_generic_color_or_prose():
    for label in ('Zone', '', 'green', 'red circle', 'maybe demand near 3666'):
        a = qualitative_zone(label)
        assert corroborated_subset(pair(a, deepcopy(a))) is None


def test_visual_zone_rejects_conflicting_type_single_family_and_global_failure():
    a, b = qualitative_zone(), qualitative_zone('supply')
    assert corroborated_subset(pair(a, b)) is None
    b = qualitative_zone('support')
    assert corroborated_subset([('gemini', a, [NOTE]), ('gemini', b, [NOTE])]) is None
    assert corroborated_subset(pair(a, b, issues_b=['unknown extraction failure'])) is None
    assert corroborated_subset(pair(a, b) + [('gemini', qualitative_zone('resistance'), [NOTE])]) is None
    assert corroborated_subset(pair(a, b) + [('gemini', deepcopy(a), ['unknown failure'])]) is None


def test_visual_zone_label_doubt_and_injected_internal_field_are_not_trusted():
    a, b = qualitative_zone(), qualitative_zone()
    for name in ('zones', 'zones.label', 'zones[0].label'):
        b['uncertain_fields'] = [name]
        assert corroborated_subset(pair(a, b)) is None
    a, b = reading(), reading()
    a['visual_zones'] = ['supply', 'injected']
    assert corroborated_subset(pair(a, b))['visual_zones'] == []


def test_visual_supply_does_not_create_sell_signal_or_levels():
    a, b = qualitative_zone('supply zone'), qualitative_zone('resistance')
    a.update(kind='signal', classification='NEW SELL SIGNAL', direction='SELL')
    b.update(kind='signal', classification='NEW SELL SIGNAL', direction='SELL')
    result = corroborated_subset(pair(a, b, issues_a=['No entry could be read.']))
    assert result['visual_zones'] == ['supply']
    assert result['kind'] == 'analysis' and result['classification'] == 'UNVERIFIED SIGNAL'
    assert result['entry_price'] is None and result['stop_loss'] is None and result['take_profits'] == []


def test_visual_zone_context_keeps_unpriced_cleaned_zone_labels():
    a, b = qualitative_zone(), qualitative_zone()
    a.update(zones=[], zone_context=['demand zone'])
    b.update(zones=[], zone_context=['support/demand'])
    result = corroborated_subset(pair(a, b))
    assert result['visual_zones'] == ['demand'] and result['zones'] == []
    assert result['partial_fields'] == ['visual_zones']


def test_waiting_zone_absent_order_direction_does_not_discard_zone_meaning():
    from signalflex.ai_analysis import standardized_compose
    a, b = qualitative_zone(), qualitative_zone('demand / support zone')
    a['uncertain_fields'] = ['direction', 'entry_price']
    b['uncertain_fields'] = ['zones.low', 'zones.high']
    result = corroborated_subset(pair(a, b, issues_a=['Unclear: direction, entry_price.'],
                                     issues_b=['Unclear: zones.high, zones.low.']))
    assert result['visual_zones'] == ['demand'] and result['entry_price'] is None
    result['_verified_partial'] = True
    output = standardized_compose(result, [NOTE], 'Gold Signals VIP', None, image=True)
    assert 'ডিমান্ড জোন' in output and 'BUY' in output
    assert '⚠️ Check:' not in output and 'MARKET VIEW' not in output


def test_present_or_trade_direction_uncertainty_remains_blocking():
    for changes in ({'direction': 'BUY'}, {'kind': 'signal'}, {'entry_price': '3630.16'}):
        a, b = qualitative_zone(), qualitative_zone()
        a.update(changes)
        b.update(changes)
        a['uncertain_fields'] = ['direction']
        assert corroborated_subset(pair(a, b, issues_a=['Unclear: direction.'])) is None
    later = deepcopy(b)
    later['zone_context'] = ['supply']
    assert corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])]) is None


def reading():
    return dict(kind='signal', classification='NEW BUY SIGNAL', symbol='XAUUSD',
                direction='BUY', order_type='MARKET', timeframe='M1',
                entry_price='3632.77', entry_zone_low=None, entry_zone_high=None,
                stop_loss='3629.11', take_profits=['3640.09'], zones=[],
                analysis='Unverified prose 9999', risk='9999', uncertain_fields=[],
                chart_labels=[dict(role=r, price=p, evidence='visible label') for r, p in
                              [('entry', '3632.77'), ('stop', '3629.11'), ('target', '3640.09')]])


def pair(a, b, issues_a=None, issues_b=None):
    return [('gemini', a, issues_a or [NOTE]), ('claude', b, issues_b or [NOTE])]


def test_missing_entry_preserves_agreed_stop_and_targets_without_trade():
    a, b = reading(), reading()
    b['entry_price'] = None
    b['chart_labels'] = [l for l in b['chart_labels'] if l['role'] != 'entry']
    result = corroborated_subset(pair(a, b, issues_b=[NOTE, 'No entry could be read.']))
    assert result['kind'] == 'analysis'
    assert result['classification'] == 'UNVERIFIED SIGNAL'
    assert result['entry_price'] is None
    assert result['stop_loss'] == '3629.11'
    assert result['take_profits'] == ['3640.09']
    assert result['missing_fields'] == ['entry_price']
    assert result['analysis'] is None and result['risk'] is None
    assert a['entry_price'] == '3632.77'


def test_current_quote_is_not_entry_and_missing_role_drops_only_stop():
    a, b = reading(), reading()
    for item in (a, b):
        item['chart_labels'][0]['role'] = 'current'
    result = corroborated_subset(pair(a, b, issues_b=[NOTE, 'Chart stop label is not independently identified.']))
    assert result['entry_price'] is None and result['stop_loss'] is None
    assert result['take_profits'] == ['3640.09']


def test_conflicting_or_uncertain_fields_are_not_rescued_by_agreement():
    a, b = reading(), reading()
    b['uncertain_fields'] = ['take_profits[0]']
    result = corroborated_subset(pair(a, b, issues_a=[NOTE, 'Source text and extracted facts conflict on: stop_loss.']))
    assert result['stop_loss'] is None and result['take_profits'] == []
    assert result['entry_price'] == '3632.77'


def test_unknown_failure_and_same_family_cannot_partially_verify():
    a = reading()
    assert corroborated_subset(pair(a, a, issues_b=['unknown failure'])) is None
    assert corroborated_subset([('gemini', a, [NOTE]), ('gemini', a, [NOTE])]) is None


def test_context_conflicts_block_pair():
    for field, value in [('symbol', 'BTCUSD'), ('direction', 'SELL'), ('kind', 'update'),
                         ('timeframe', 'M5'), ('order_type', 'LIMIT')]:
        a, b = reading(), reading()
        b[field] = value
        assert corroborated_subset(pair(a, b)) is None


def test_targets_are_not_intersected_and_renumbered():
    a, b = reading(), reading()
    b['take_profits'] = ['3640.09', '3645']
    assert corroborated_subset(pair(a, b))['take_profits'] == []


def test_named_zone_requires_same_name_boundaries_and_roles():
    a = reading()
    a.update(kind='analysis', classification='GENERAL MESSAGE', entry_price=None,
             stop_loss=None, take_profits=[], zones=[dict(label='Buy zone', low='3666.13', high='3669.06')],
             chart_labels=[dict(role=r, price=p, evidence='boundary label') for r, p in
                           [('zone_low', '3666.13'), ('zone_high', '3669.06')]])
    b = deepcopy(a)
    b['zones'][0]['label'] = ' BUY   ZONE '
    result = corroborated_subset(pair(a, b))
    assert result['zones'] == a['zones'] and result['entry_price'] is None
    b['chart_labels'][0]['role'] = 'current'
    assert corroborated_subset(pair(a, b)) is None


def test_caption_number_does_not_replace_role_evidence():
    a, b = reading(), reading()
    a['chart_labels'] = b['chart_labels'] = []
    assert corroborated_subset(pair(a, b), source_text='3632.77 3629.11 3640.09') is None


def test_update_context_remains_update():
    a, b = reading(), reading()
    for item in (a, b):
        item.update(kind='update', classification='TAKE PROFIT UPDATE')
    result = corroborated_subset(pair(a, b))
    assert result['kind'] == 'update' and result['classification'] == 'TAKE PROFIT UPDATE'


def test_later_role_backed_conflict_vetoes_old_agreement_per_field():
    a, b, later = reading(), reading(), reading()
    later['stop_loss'] = '3628.11'
    later['chart_labels'][1]['price'] = '3628.11'
    later['market'] = 'different optional market'
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])])
    assert result['stop_loss'] is None
    assert result['take_profits'] == ['3640.09']
    assert result['missing_fields'] == ['stop_loss']


def test_missing_or_unsupported_later_values_do_not_veto():
    a, b, later = reading(), reading(), reading()
    later.update(entry_price=None, stop_loss='9999', take_profits=['9999'])
    later['chart_labels'] = []
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])])
    assert result['entry_price'] == '3632.77'
    assert result['stop_loss'] == '3629.11' and result['take_profits'] == ['3640.09']


def test_explicit_later_targets_veto_entire_array_not_intersection():
    a, b, later = reading(), reading(), reading()
    later['take_profits'] = ['3640.09', '3645.11']
    later['chart_labels'].append(dict(role='target', price='3645.11', evidence='Target label'))
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])])
    assert result['take_profits'] == [] and result['stop_loss'] == '3629.11'


def test_later_same_named_zone_boundary_conflict_is_vetoed():
    a, b, later = reading(), reading(), reading()
    for item in (a, b, later):
        item['zones'] = [dict(label='Demand', low='3630', high='3631')]
        item['chart_labels'] += [dict(role=r, price=p, evidence='Boundary') for r, p in
                                [('zone_low', '3630'), ('zone_high', '3631')]]
    later['zones'][0]['low'] = '3629.5'
    later['chart_labels'][-2]['price'] = '3629.5'
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])])
    assert result['zones'] == [] and result['stop_loss'] == '3629.11'


def test_different_instrument_later_reading_does_not_veto():
    a, b, later = reading(), reading(), reading()
    later.update(symbol='BTCUSD', stop_loss='99')
    later['chart_labels'][1]['price'] = '99'
    assert corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])])['stop_loss'] == '3629.11'


def test_optional_bias_market_difference_preserves_agreed_sl_tp():
    a, b = reading(), reading()
    a.update(bias='bullish', market='gold')
    b.update(bias=None, market='forex', entry_price=None)
    b['chart_labels'] = [l for l in b['chart_labels'] if l['role'] != 'entry']
    result = corroborated_subset(pair(a, b, issues_b=[NOTE, 'No entry could be read.']))
    assert result['stop_loss'] == '3629.11' and result['take_profits'] == ['3640.09']
    assert result['entry_price'] is None and result['kind'] == 'analysis'
    assert result['bias'] is None and result['market'] is None


def test_explicit_later_uncertainty_vetoes_identical_target_value():
    a, b, later = reading(), reading(), reading()
    later['uncertain_fields'] = ['take_profits[0]']
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])])
    assert result['take_profits'] == [] and result['stop_loss'] == '3629.11'


def test_later_unclear_issue_vetoes_only_named_field():
    a, b, later = reading(), reading(), reading()
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE, 'Unclear: stop_loss.'])])
    assert result['stop_loss'] is None and result['take_profits'] == ['3640.09']


def test_missing_entry_and_stop_completed_only_from_own_unique_labels():
    a, b = reading(), reading()
    b.update(entry_price=None, stop_loss=None, take_profits=[])
    b['uncertain_fields'] = ['take_profits']
    result = corroborated_subset(pair(a, b, issues_b=[NOTE, 'No entry could be read.']))
    assert result['entry_price'] == '3632.77' and result['stop_loss'] == '3629.11'
    assert result['take_profits'] == [] and result['classification'] == 'UNVERIFIED SIGNAL'
    assert b['entry_price'] is None and b['stop_loss'] is None


def test_label_completion_rejects_current_multiple_uncertain_and_unknown():
    for mode in ('current', 'multiple', 'uncertain', 'unknown'):
        a, b = reading(), reading()
        b['entry_price'] = None
        issues = [NOTE, 'No entry could be read.']
        if mode == 'current':
            b['chart_labels'][0]['role'] = 'current'
        elif mode == 'multiple':
            b['chart_labels'].append(dict(role='entry', price='3632.87', evidence='Another tag'))
        elif mode == 'uncertain':
            b['uncertain_fields'] = ['entry_price']
        else:
            issues.append('Unknown failure')
        result = corroborated_subset(pair(a, b, issues_b=issues))
        assert result is None or result['entry_price'] is None


def test_label_completion_never_overwrites_price_or_entry_zone():
    a, b = reading(), reading()
    b['entry_price'] = '3632.87'
    assert corroborated_subset(pair(a, b))['entry_price'] is None
    b.update(entry_price=None, entry_zone_low='3632.5', entry_zone_high='3633')
    assert corroborated_subset(pair(a, b))['entry_price'] is None


def test_completed_entry_rechecks_stop_and_target_geometry():
    for entry in ('3628', '3641'):
        a, b = reading(), reading()
        for item in (a, b):
            item['entry_price'] = None
            item['chart_labels'][0]['price'] = entry
        assert corroborated_subset(pair(a, b, issues_a=[NOTE, 'No entry could be read.'],
                                        issues_b=[NOTE, 'No entry could be read.'])) is None


def test_completed_stop_rechecks_geometry_without_breaking_updates():
    a, b = reading(), reading()
    for item in (a, b):
        item['stop_loss'] = None
        item['chart_labels'][1]['price'] = '3633'
    assert corroborated_subset(pair(a, b)) is None
    for item in (a, b):
        item.update(kind='update', classification='STOP LOSS UPDATE')
    assert corroborated_subset(pair(a, b))['stop_loss'] == '3633'


def test_target_explanation_commas_do_not_discard_independently_agreed_entry():
    a, b = reading(), reading()
    reason = ('take_profits — target overlaps the live quote, '
              'no separate independent target tag is visible')
    b['uncertain_fields'] = [reason]
    b['chart_labels'] = [label for label in b['chart_labels'] if label['role'] == 'entry']
    result = corroborated_subset(pair(a, b, issues_b=[NOTE, f'Unclear: {reason}.',
        'Chart stop label is not independently identified.',
        'Chart target label is not independently identified.']))
    assert result['entry_price'] == '3632.77'
    assert result['stop_loss'] is None and result['take_profits'] == []
    assert result['partial_fields'] == ['entry_price']
    assert b['uncertain_fields'] == [reason]


def test_multiple_atomic_uncertainties_with_internal_commas_block_only_their_fields():
    a, b = reading(), reading()
    reasons = ['take_profits: unclear label, pixels overlap', 'stop_loss—unreadable']
    b['uncertain_fields'] = reasons
    issue = 'Unclear: ' + ', '.join(sorted(reasons)) + '.'
    result = corroborated_subset(pair(a, b, issues_b=[NOTE, issue]))
    assert result['entry_price'] == '3632.77'
    assert result['stop_loss'] is None and result['take_profits'] == []


def test_unknown_uncertainty_and_unmatched_issue_remain_fail_closed():
    a, b = reading(), reading()
    b['uncertain_fields'] = ['unrecognized_field — bad image, unreadable']
    assert corroborated_subset(pair(a, b, issues_b=[NOTE,
        'Unclear: unrecognized_field — bad image, unreadable.'])) is None
    b['uncertain_fields'] = ['take_profits — overlapping pixels, unreadable']
    assert corroborated_subset(pair(a, b, issues_b=[NOTE,
        'Unclear: take_profits, unknown_failure.'])) is None


def test_later_atomic_target_uncertainty_vetoes_target_despite_commas():
    a, b, later = reading(), reading(), reading()
    reason = 'take_profits—unclear label, may be live quote'
    later['uncertain_fields'] = [reason]
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE, f'Unclear: {reason}.'])])
    assert result['entry_price'] == '3632.77' and result['stop_loss'] == '3629.11'
    assert result['take_profits'] == []


def test_bare_numeric_timeframes_match_types_without_inventing_a_unit():
    a, b = reading(), reading()
    a['timeframe'], b['timeframe'] = 1, '1'
    assert corroborated_subset(pair(a, b))['entry_price'] == '3632.77'
    b['timeframe'] = 'M1'
    assert corroborated_subset(pair(a, b)) is None


def update_reading():
    item = reading()
    item.update(kind='update', classification='SIGNAL UPDATE', direction=None,
                entry_price=None, stop_loss=None, take_profits=[],
                key_levels=['3666.13', '3669.06', '3682.23'],
                chart_labels=[dict(role='target', price='3682.23', evidence='TARGET line on axis'),
                              dict(role='current', price='3673.73', evidence='Countdown quote')])
    return item


def test_update_indexed_boundary_doubt_preserves_independent_target_and_zone():
    a, b = update_reading(), update_reading()
    for item in (a, b):
        item['zone_context'] = ['demand']
        item['uncertain_fields'] = ['zones[0].low', 'zones[0].high',
                                    'key_levels[0]', 'key_levels[1]']
    result = corroborated_subset(pair(a, b))
    assert result['visual_zones'] == ['demand']
    assert result['key_levels'] == ['3682.23']
    assert result['entry_price'] is None and result['stop_loss'] is None
    assert result['take_profits'] == [] and result['kind'] == 'update'
    b['uncertain_fields'].append('key_levels[2]')
    assert corroborated_subset(pair(a, b))['key_levels'] == []


def test_indexed_key_doubt_tracks_value_across_provider_array_order():
    a, b, later = update_reading(), update_reading(), update_reading()
    later['key_levels'] = ['3682.23', '3666.13']
    later['uncertain_fields'] = ['key_levels[0]']
    assert corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])]) is None
    for name in ('key_levels[99]', 'key_levels[-1]', 'key_levels[0] unclear'):
        b['uncertain_fields'] = [name]
        assert corroborated_subset(pair(a, b)) is None


def test_clean_remaps_uncertain_index_after_deduplication_and_invalid_prices():
    from signalflex.ai_analysis import clean
    raw = update_reading()
    raw['key_levels'] = ['bad', '3666.13', '3666.13', '3682.23']
    raw['uncertain_fields'] = ['key_levels[3]']
    result = clean(raw)
    assert result['key_levels'] == ['3666.13', '3682.23']
    assert result['uncertain_fields'] == ['key_levels[1]']
    raw['uncertain_fields'] = ['key_levels[0]']
    assert clean(raw)['uncertain_fields'] == ['key_levels']


def test_update_preserves_agreed_target_level_without_promoting_to_trade():
    a, b, later = update_reading(), update_reading(), update_reading()
    b['uncertain_fields'] = ['zones.CANDLE FAILED area.low', 'zones.CANDLE FAILED area.high']
    later['key_levels'] = ['3682.23']
    result = corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])])
    assert result['kind'] == 'update' and result['classification'] == 'SIGNAL UPDATE'
    assert result['key_levels'] == ['3682.23']
    assert result['entry_price'] is None and result['stop_loss'] is None and result['take_profits'] == []
    assert result['partial_fields'] == ['key_levels']
    assert result['chart_labels'] == [a['chart_labels'][0]]
    from signalflex.ai_analysis import standardized_compose
    result['_verified_partial'] = True
    output = standardized_compose(result, [NOTE], 'Gold Signals VIP', None, image=True)
    assert '3682.23' in output and '3673.73' not in output
    assert 'নতুন এন্ট্রির নির্দেশ নয়' in output
    assert 'BUY SIGNAL' not in output and 'SELL SIGNAL' not in output
    assert '⚠️ Check:' not in output


def test_key_level_needs_matching_role_and_never_uses_current_quote():
    for mode in ('different_role', 'current', 'missing_evidence'):
        a, b = update_reading(), update_reading()
        if mode == 'different_role':
            b['chart_labels'][0]['role'] = 'resistance'
        elif mode == 'current':
            b['chart_labels'].append(dict(role='current', price='3682.23', evidence='Live quote'))
        else:
            b['chart_labels'][0]['evidence'] = ''
        assert corroborated_subset(pair(a, b)) is None


def test_later_same_role_level_conflict_and_target_uncertainty_veto_level():
    a, b, later = update_reading(), update_reading(), update_reading()
    later['key_levels'] = ['3683.23']
    later['chart_labels'][0]['price'] = '3683.23'
    assert corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])]) is None
    later['key_levels'] = []
    assert corroborated_subset(pair(a, b) + [('gemini', later, [NOTE])]) is None
    b['uncertain_fields'] = ['take_profits — target tag unclear']
    assert corroborated_subset(pair(a, b)) is None
    b['uncertain_fields'] = ['key_levels']
    assert corroborated_subset(pair(a, b)) is None


def test_support_and_resistance_levels_preserve_precision_without_entry():
    a, b = update_reading(), update_reading()
    for item in (a, b):
        item.update(kind='analysis', classification='GENERAL MESSAGE', key_levels=['3600.00', '3700.50'],
            chart_labels=[dict(role='support', price='3600.00', evidence='Support label'),
                          dict(role='resistance', price='3700.50', evidence='Resistance label')])
    result = corroborated_subset(pair(a, b))
    assert result['key_levels'] == ['3600.00', '3700.50']
    assert result['kind'] == 'analysis' and result['entry_price'] is None
