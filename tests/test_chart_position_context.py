import pytest
from signalflex import ai_analysis, signal_format


def chart():
    return {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY',
            'entry_price': '3632.77', 'stop_loss': '3629.11', 'take_profits': ['3640.09'],
            'visible_text': 'entry 3632.77 stop 3629.11 target 3640.09',
            'analysis': 'চিহ্নিত BUY সেটআপের লেভেলগুলো দেওয়া হয়েছে।'}


def test_observed_position_labels_keep_precision_and_two_rr():
    item = ai_analysis.clean(chart(), source_text='XAUUSD 1M')
    assert item['classification'] == 'NEW BUY SIGNAL'
    assert ai_analysis.risk_reward(item) == ['1:2']
    assert signal_format.level_issues(item) == []
    output = ai_analysis.standardized_compose(item, [], 'Gold Signals VIP', None)
    for value in ('3632.77', '3629.11', '3640.09'):
        assert value in output
    assert '3632.87' not in output  # current-price ticker is not the entry


@pytest.mark.parametrize('caption', ['XAUUSD 1M Waiting', 'WAITING FOR CONFIRMATION ON ZONE',
    'XAGUSD 1M(SILVER) REJECTION NEEDED', 'CANDLE IS TOO BIG FOR MAKING ENTRY'])
def test_waiting_chart_cannot_become_new_order(caption):
    item = ai_analysis.clean(chart(), source_text=caption)
    assert item['kind'] == 'analysis'
    assert item['classification'] == 'GENERAL MESSAGE'
    assert 'BUY SIGNAL' not in ai_analysis.standardized_compose(item, [], 'Example', None)


@pytest.mark.parametrize('caption,expected', [('ENTERED', 'SIGNAL UPDATE'),
    ('MAKING SL CTC', 'BREAK EVEN UPDATE'), ('BOOKING 80% PROFIT', 'SIGNAL UPDATE'),
    ('RESULT XAUUSD 1M', 'SIGNAL UPDATE'), ('TARGET HIT 1:2', 'TAKE PROFIT UPDATE')])
def test_provider_followups_preserve_update_intent(caption, expected):
    item = ai_analysis.clean(chart(), source_text=caption)
    assert item['classification'] == expected
    output = ai_analysis.standardized_compose(item, [], 'Example', None)
    assert 'TRADE UPDATE' in output and 'RR ' not in output


def test_unreadable_chart_prices_are_never_filled_from_historical_rr():
    item = ai_analysis.clean({'kind': 'analysis', 'direction': 'BUY'}, source_text='1:7')
    assert not item['entry_price'] and not item['stop_loss'] and not item['take_profits']
    assert ai_analysis.risk_reward(item) == []
