from signalflex import ai_analysis


def test_non_trading_image_does_not_become_market_view_or_order():
    item = ai_analysis.clean({'kind': 'other', 'analysis': 'এটি পিৎজার ছবি; বাজার বা ট্রেডের তথ্য নেই।',
        'direction': 'BUY', 'symbol': 'PIZZA', 'entry_price': '10', 'take_profits': ['20']})
    output = ai_analysis.standardized_compose(item, [], 'Example', None, image=True)
    assert 'পিৎজার ছবি' in output and 'সাধারণ বার্তা' in output
    for unwanted in ('MARKET VIEW', 'BUY SIGNAL', 'Entry:', 'Take Profit:', 'PIZZA', 'বিশেষ দ্রষ্টব্য'):
        assert unwanted not in output


def test_greeting_and_real_market_analysis_are_distinct():
    greeting = ai_analysis.clean({'kind': 'other', 'analysis': 'সকালের শুভেচ্ছা জানানো হয়েছে।'})
    output = ai_analysis.standardized_compose(greeting, [], 'Example', None)
    assert 'শুভেচ্ছা' in output and 'MARKET VIEW' not in output
    chart = ai_analysis.clean({'kind': 'analysis', 'symbol': 'XAUUSD',
        'analysis': 'দাম সাপোর্টের কাছে আছে।', 'bias': 'bullish'})
    assert 'BULLISH VIEW' in ai_analysis.standardized_compose(chart, [], 'Example', None)


def test_update_with_direction_is_not_new_signal():
    item = ai_analysis.clean({'kind': 'signal', 'direction': 'BUY', 'symbol': 'XAUUSD',
        'analysis': 'প্রথম টার্গেট পূরণ হয়েছে।'}, source_text='TP1 hit')
    output = ai_analysis.standardized_compose(item, [], 'Example', None)
    assert 'TRADE UPDATE' in output and 'BUY SIGNAL' not in output


def test_unavailable_analysis_does_not_claim_non_trading_content():
    item = ai_analysis.clean({'kind': 'other', 'classification': 'UNVERIFIED SIGNAL'})
    output = ai_analysis.standardized_compose(item, ['provider unavailable'], 'Example', None)
    assert 'বিশ্লেষণ অসম্পূর্ণ' in output and 'নিশ্চিতভাবে বোঝা যায়নি' in output
    assert 'সাধারণ বার্তা' not in output and 'MARKET VIEW' not in output


def test_prompt_requires_bangla_without_changing_numeric_facts():
    assert 'natural Bangla' in ai_analysis.PROMPT
    assert 'same digits and decimals' in ai_analysis.PROMPT
    assert 'Mixed posts must be understood as a whole' in ai_analysis.PROMPT


def test_subject_headline_and_no_invented_motive():
    item = ai_analysis.clean({'kind': 'other', 'headline': 'পিৎজার ছবি',
        'analysis': 'একটি পিৎজার ছবি পাঠানো হয়েছে।'})
    output = ai_analysis.standardized_compose(item, [], 'Example', None, image=True)
    assert output.startswith('💬 পিৎজার ছবি')
    assert 'Do not guess why someone posted a photo' in ai_analysis.PROMPT
    assert 'পিৎজার ছবি' not in ai_analysis.standardized_compose(item, ['unclear'], 'Example', None).splitlines()[0]


def test_labeled_chart_signal_retains_all_levels_and_bangla_analysis():
    for direction, stop, targets in [('BUY', '3490.25', ['3510.25', '3520.25', '3530.25', '3540.25']),
                                     ('SELL', '3510.25', ['3490.25', '3480.25', '3470.25', '3460.25'])]:
        item = ai_analysis.clean({'kind': 'signal', 'direction': direction, 'symbol': 'XAUUSD',
            'entry_price': '3500.25', 'stop_loss': stop, 'take_profits': targets,
            'analysis': 'চার্টে চিহ্নিত ট্রেডের লেভেলগুলো দেওয়া হয়েছে।'})
        output = ai_analysis.standardized_compose(item, [], 'Example', None, image=True)
        assert direction + ' SIGNAL' in output
        assert 'Entry: 3500.25' in output and 'Stop Loss: ' + stop in output
        for i, target in enumerate(targets, 1):
            assert f'TP{i}: {target}' in output
        assert item['analysis'] in output
