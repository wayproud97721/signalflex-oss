from datetime import datetime, timezone

import pytest

from signalflex import ai_analysis, signal_format


def signal(**changes):
    return {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY', 'order_type': 'limit',
        'entry_price': '3500.00', 'stop_loss': '3490.00', 'take_profits': ['3510.00', '3520.00'],
        'analysis': 'Source describes a pullback entry.', **changes}


def test_standard_template_analysis_first_source_and_original_bdt_last():
    text = signal_format.render(signal(), [], 'Example', datetime(2026, 11, 26, 15, 2, 3, tzinfo=timezone.utc))
    assert text.startswith('━━━━━━━━━━━━━━━━━━\n🤖 SIGNALFLEX AI ANALYSIS\n━━━━━━━━━━━━━━━━━━')
    assert text.index('AI Analysis:') < text.index('🟢 XAUUSD — BUY')
    assert 'NEW BUY SIGNAL' in text and 'Order Type: LIMIT' in text
    assert '📍 Entry: 3500.00' in text and '🛑 Stop Loss: 3490.00' in text
    assert '🎯 TP1: 3510.00' in text and '🎯 TP2: 3520.00' in text
    assert '📊 Risk Reward: TP1 1:1.00; TP2 1:2.00 (provided entry)' in text
    assert text.endswith('📡 From Source: Example\n📅 Posted: 26 Nov 2026\n🕒 Time: 21:02:03 BDT')


def test_sell_zone_midpoint_rr_is_exact_and_identifies_target():
    item = signal(direction='SELL', entry_price=None, entry_zone_low='3500', entry_zone_high='3502',
        stop_loss='3511', take_profits=['3491', '3481'])
    text = signal_format.render(item, [], 'Example', None)
    assert '🔴 XAUUSD — SELL' in text
    assert 'TP1 1:1.00; TP2 1:2.00 (entry-zone midpoint 3501)' in text
    assert '📅 Posted: NOT PROVIDED' in text


@pytest.mark.parametrize('category', sorted(signal_format.UPDATE_CLASSES))
def test_partial_update_is_concise_and_not_a_new_order(category):
    item = {'kind': 'update', 'classification': category, 'symbol': 'XAUUSD',
        'stop_loss': '3500.00', 'analysis': 'The provider updated the earlier signal.'}
    text = signal_format.render(item, [], 'Example', None)
    assert category in text and 'Stop Loss: 3500.00' in text
    assert 'Order Type:' not in text and 'Risk Reward:' not in text
    assert 'Entry:' not in text and 'Take Profit: NOT PROVIDED' not in text
    assert 'NEW BUY SIGNAL' not in text and 'NEW SELL SIGNAL' not in text


def test_general_image_summary_does_not_create_trade_fields():
    text = signal_format.render({'kind': 'other', 'classification': 'GENERAL MESSAGE',
        'analysis': 'The provider shared a session schedule.'}, [], 'Example', None)
    assert 'The provider shared a session schedule.' in text
    assert 'GENERAL MESSAGE' in text and 'Order Type:' not in text
    assert '📡 From Source: Example' in text


@pytest.mark.parametrize('text,expected', [
    ('XAUUSD BUY position update', 'SIGNAL UPDATE'),
    ('XAUUSD BUY move SL to 3495', 'STOP LOSS UPDATE'),
    ('XAUUSD BUY TP2 hit', 'TAKE PROFIT UPDATE'),
    ('XAUUSD BUY move SL to entry', 'BREAK EVEN UPDATE'),
    ('XAUUSD BUY order cancelled', 'SIGNAL CANCELLED'),
    ('XAUUSD BUY close now', 'TRADE CLOSED'),
])
def test_source_updates_never_become_new_trades(text, expected):
    item = ai_analysis.clean(signal(classification='NEW BUY SIGNAL'), source_text=text)
    assert signal_format.classify(item) == expected
    rendered = signal_format.render(item, [], 'Example', None)
    assert expected in rendered and 'NEW BUY SIGNAL' not in rendered


@pytest.mark.parametrize('kind', ['other', 'analysis'])
def test_general_buy_sell_discussion_is_not_a_new_trade(kind):
    item = ai_analysis.clean(signal(kind=kind, classification='NEW BUY SIGNAL'))
    text = signal_format.render(item, [], 'Example', None)
    assert 'GENERAL MESSAGE' in text
    assert '🟢 XAUUSD — BUY' not in text
    assert '📍 Entry:' not in text


def test_missing_and_ambiguous_fields_are_explicit():
    item = signal(entry_price=None, stop_loss=None, take_profits=[], order_type=None,
        uncertain_fields=['stop_loss'])
    text = signal_format.render(item, [], 'Example', None)
    assert 'Entry: NOT PROVIDED' in text
    assert 'Stop Loss: UNVERIFIED' in text
    assert 'Take Profit: NOT PROVIDED' in text
    assert 'Order Type: NOT PROVIDED' in text
    assert 'Risk Reward: UNVERIFIED' in text
    assert 'Validation: UNVERIFIED' in text


def test_every_target_and_original_numeric_string_survives_without_truncation():
    targets = [f'{3510 + i}.0000' for i in range(150)]
    item = ai_analysis.clean(signal(take_profits=targets + [targets[-1]]))
    assert item['take_profits'] == targets + [targets[-1]]
    rendered = signal_format.render(item, [], 'Example', None)
    assert '🎯 TP151: 3659.0000' in rendered
    assert len(rendered) > 4000
    assert rendered.endswith('🕒 Time: NOT PROVIDED BDT')


@pytest.mark.parametrize('changes', [
    {'stop_loss': '3500.00'},
    {'entry_zone_low': '3498', 'entry_zone_high': '3502', 'stop_loss': '3500'},
    {'take_profits': ['3490']},
    {'take_profits': ['3520', '3510']},
])
def test_inconsistent_levels_are_unverified_and_not_repaired(changes):
    item = signal(**changes)
    before = dict(item)
    rendered = signal_format.render(item, [], 'Example', None)
    assert 'UNVERIFIED SIGNAL' in rendered and 'Risk Reward: UNVERIFIED' in rendered
    assert item == before


def test_text_and_image_conflict_requires_review():
    item = ai_analysis.clean(signal(direction='SELL', entry_price='3500', stop_loss='3510',
        take_profits=['3490'], visible_text='SELL 3500 SL 3510 TP 3490'))
    issues = ai_analysis.verify(item, source_text='BUY XAUUSD 3500 SL 3490 TP 3510', image=True, standardized=True)
    assert any('Source text and extracted facts conflict' in issue and 'direction' in issue for issue in issues)
    assert 'UNVERIFIED SIGNAL' in signal_format.render(item, issues, 'Example', None)


def test_break_even_update_does_not_get_new_signal_sl_error():
    item = ai_analysis.clean(signal(entry_price='3500', stop_loss='3500', take_profits=[]),
        source_text='XAUUSD BUY move SL to entry 3500')
    issues = ai_analysis.verify(item, source_text='XAUUSD BUY move SL to entry 3500', standardized=True)
    assert not any('Stop loss is not' in issue for issue in issues)
    assert item['classification'] == 'BREAK EVEN UPDATE'


def test_both_ai_routes_use_latest_owner_format():
    item = ai_analysis.clean(signal())
    assert ai_analysis.compose(item, [], 'Example', None).startswith('🟢 ')
    output = ai_analysis.standardized_compose(item, [], 'Example', None)
    assert output.startswith('🟢 ')
    assert item['analysis'] in output
    assert 'From Source: Example' in output


def test_ambiguous_classification_never_gets_new_signal_label():
    item = ai_analysis.clean(signal(classification='NEW SELL SIGNAL'))
    assert signal_format.classify(item) == 'UNVERIFIED SIGNAL'
    assert 'NEW BUY SIGNAL' not in signal_format.render(item, [], 'Example', None)


def test_uncertain_chart_prices_and_narrative_are_not_presented_as_facts():
    item = signal(kind='update', classification='SIGNAL UPDATE',
        analysis='Price rejected from the 3576-3580 resistance.',
        zones=[{'label':'resistance', 'low':'3576', 'high':'3580'}],
        key_levels=['3564.70'], uncertain_fields=['zones.high', 'key_levels'])
    output = signal_format.render(item, [], 'Gold Signals VIP', None)
    assert 'Price rejected' not in output
    assert '3580' not in output and '3564.70' not in output
    assert 'Unclear chart prices omitted' in output
    assert output.count('🔎 Validation:') == 1
    assert item['zones'][0]['high'] == '3580'


def test_image_review_hides_chart_levels_even_without_model_uncertainty():
    item = signal(kind='analysis', zones=[{'label':'resistance','low':'3576','high':'3580'}],
        key_levels=['3564.70'], uncertain_fields=[])
    output = signal_format.render(item, ['Image-only prices rely on AI reading; verify them against the original image.'], 'Example', None)
    assert '3580' not in output and '3564.70' not in output
    assert 'GENERAL MESSAGE' in output and 'UNVERIFIED' in output


def test_review_output_is_compact_and_keeps_technical_details_internal():
    item = {'kind': 'update', 'classification': 'SIGNAL UPDATE', 'symbol': 'XAUUSD',
        'timeframe': 'M1', 'analysis': 'A confident but unsupported claim.',
        'zones': [{'label': 'supply', 'low': '3576', 'high': '3578'}],
        'key_levels': ['3576'], 'uncertain_fields': ['zones.high (resistance area)', 'zones.label']}
    issues = ['Unclear: zones.high (resistance area), zones.label.',
        'Image-only prices rely on AI reading; verify them against the original image.']
    text = signal_format.render(item, issues, 'Gold Signals VIP',
        datetime(2026, 11, 26, 12, 26, 23, tzinfo=timezone.utc))
    assert len(text) < 500
    assert text.count('UNVERIFIED') == 1
    assert 'zones.high' not in text and 'zones.label' not in text and 'Review:' not in text
    assert 'unsupported claim' not in text and '3576' not in text
    assert 'SIGNAL UPDATE' in text and 'Timeframe: M1' in text
    assert '18:26:23 BDT' in text and 'Gold Signals VIP' in text
    assert len(issues) == 2 and item['zones'][0]['high'] == '3578'
