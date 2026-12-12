import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from signalflex import ai_review_route as route
from signalflex.ai_provider import ProviderUnavailable


def test_blind_target_recheck_resolves_live_quote_confusion_without_price_hints(monkeypatch):
    rows = [{'id': 1, 'provider': 'gemini', 'model': 'gemini'},
            {'id': 2, 'provider': 'anthropic', 'model': 'claude'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    base = dict(kind='signal', symbol='XAUUSD', direction='BUY', timeframe='M1',
        entry_price='3630.16', stop_loss='3628.40', take_profits=['3642.78'],
        visible_text='3630.16 3628.40 3642.78 3633.54',
        chart_labels=[dict(role=r, price=p, evidence='attached tag') for r, p in
            [('entry','3630.16'), ('stop','3628.40'), ('target','3642.78'), ('current','3633.54')]])
    calls = []
    async def attempt(pool, row, prompt, schema, *args, **kwargs):
        calls.append(row['id'])
        if 'targets_legible' in schema['properties']:
            assert '3642.78' not in prompt and '3633.54' not in prompt
            return dict(stop_loss='3628.40', take_profits=['3642.78'], current_price='3633.54',
                stop_legible=True, targets_legible=True, distinct_from_current=True,
                evidence='Reward endpoint separate from countdown'), {'model':'claude'}
        item = deepcopy(base)
        if row['id'] == 2:
            item['chart_labels'] = [l for l in item['chart_labels'] if l['role'] in ('entry','current')]
            item['uncertain_fields'] = ['take_profits — may be current price']
        return item, {'model':row['model']}
    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    provider = SimpleNamespace(free_only=False, provider_factory=None)
    item, issues = asyncio.run(route.interpret(None, provider, 'XAUUSD 1M', b'image', 'image/png', b'image'))
    assert calls == [1, 2, 2] and not issues
    assert item['take_profits'] == ['3642.78'] and item['stop_loss'] == '3628.40'
    assert item['verification_readings'][-1]['target_recheck_attempt']['status'] == 'accepted'


def test_retry_order_stops_after_three_and_keeps_diagnostics(monkeypatch):
    rows = [{'id': 1, 'provider': 'gemini', 'model': 'gemini'},
            {'id': 2, 'provider': 'custom', 'model': 'claude-sonnet'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    attempts = []
    async def attempt(pool, row, *args, **kwargs):
        attempts.append(row['id'])
        return {'kind': 'signal', 'direction': 'BUY', 'entry_price': '999'}, {'model': row['model']}
    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    monkeypatch.setattr(route.ai_analysis, 'verify', lambda *a, **k: ['unreadable'])
    provider = SimpleNamespace(free_only=False, provider_factory=None)
    item, issues = asyncio.run(route.interpret(None, provider, 'signal', b'image', 'image/png', b'image'))
    assert attempts == [1, 2, 1] and 'unreadable' in issues
    safe = route.safe_reading(item, issues)
    assert safe['entry_price'] is None and safe['direction'] is None
    assert item['entry_price'] == '999'


def test_valid_second_reading_stops_and_keeps_selected_provider(monkeypatch):
    rows = [{'id': 1, 'provider': 'gemini', 'model': 'gemini'},
            {'id': 2, 'provider': 'anthropic', 'model': 'claude'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    attempts = []
    async def attempt(pool, row, *args, **kwargs):
        attempts.append(row['id'])
        if row['id'] == 1:
            raise ProviderUnavailable('busy')
        return {'kind': 'other'}, {'model': 'claude'}
    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    monkeypatch.setattr(route.ai_analysis, 'verify', lambda *a, **k: [])
    provider = SimpleNamespace(free_only=False, provider_factory=None)
    _, issues = asyncio.run(route.interpret(None, provider, 'hello', None, None, None))
    assert attempts == [1, 2] and not issues and provider.last_info['model'] == 'claude'


def test_paused_connections_are_not_called_and_fallback_is_explicit(monkeypatch):
    row = {'id': 1, 'provider': 'gemini', 'model': 'gemini'}
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=([], [row])))
    attempt = AsyncMock()
    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    provider = SimpleNamespace(free_only=True, provider_factory=None)
    item, issues = asyncio.run(route.interpret(None, provider, 'UPDATE', None, None, None))
    assert issues and provider.last_info is None
    attempt.assert_not_called()
    assert not route.safe_reading(item, issues)['take_profits']


def test_image_agreement_requires_all_other_checks_to_pass():
    item = route.ai_analysis.clean({'kind': 'signal', 'symbol': 'XAUUSD',
        'direction': 'BUY', 'entry_price': '3500', 'stop_loss': '3490',
        'take_profits': ['3520'], 'visible_text': 'Entry 3500 SL 3490 TP 3520'})
    note = [route.IMAGE_READING_NOTE]
    assert route.corroborated(item, dict(item), note, note)
    assert not route.corroborated(item, dict(item, entry_price='3501'), note, note)
    assert not route.corroborated(item, item, note, note + ['Unclear: entry_price.'])
    assert not route.corroborated(item, item, note, note + ['zones 3579 was not found in the post.'])


def test_safe_reading_removes_numeric_risk_prose():
    item = route.ai_analysis.clean({'kind': 'update', 'risk': 'Invalid above 3579',
        'analysis': 'Price moved to 3579'})
    safe = route.safe_reading(item, ['unclear'])
    assert not safe['risk'] and not safe['analysis']


def test_two_provider_image_readings_corroborate(monkeypatch):
    rows = [{'id': 1, 'provider': 'gemini', 'model': 'gemini'},
            {'id': 2, 'provider': 'anthropic', 'model': 'claude'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    calls = []
    async def attempt(pool, row, *args, **kwargs):
        calls.append(row['id'])
        return {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY',
            'entry_price': '3500', 'stop_loss': '3490', 'take_profits': ['3520'],
            'visible_text': 'Entry 3500 SL 3490 TP 3520',
            'chart_labels': [{'role': role, 'price': price, 'evidence': 'Labeled boundary'}
                for role, price in [('entry', '3500'), ('stop', '3490'), ('target', '3520')]]}, {'model': row['model']}
    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    provider = SimpleNamespace(free_only=False, provider_factory=None)
    item, issues = asyncio.run(route.interpret(None, provider, '', b'image', 'image/png', b'image'))
    assert calls == [1, 2] and not issues
    assert item['entry_price'] == '3500'


def test_current_quote_cannot_substitute_for_entry_boundary():
    item = route.ai_analysis.clean({'kind': 'signal', 'entry_price': '3632.87',
        'stop_loss': '3629.11', 'take_profits': ['3640.09'], 'chart_labels': [
            {'role': 'current', 'price': '3632.87', 'evidence': 'Green quote with timer'},
            {'role': 'entry', 'price': '3632.77', 'evidence': 'Grey shared boundary tag'},
            {'role': 'stop', 'price': '3629.11', 'evidence': 'Lower risk boundary'},
            {'role': 'target', 'price': '3640.09', 'evidence': 'Upper reward boundary'}]})
    assert route.label_issues(item, 'XAUUSD 1M') == ['Chart entry label is not independently identified.']
    item['entry_price'] = '3632.77'
    assert route.label_issues(item, 'XAUUSD 1M') == []
    item['chart_labels'] = []
    assert len(route.label_issues(item, 'XAUUSD 1M')) == 3
    assert not route.label_issues(item, 'Entry 3632.77 SL 3629.11 TP 3640.09')


def test_trade_agreement_ignores_optional_annotations_but_never_price_conflict():
    first = route.ai_analysis.clean({'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY',
        'entry_price': '3632.77', 'stop_loss': '3629.11', 'take_profits': ['3640.09'],
        'bias': 'bullish', 'market': 'gold', 'key_levels': ['3630']})
    second = dict(first, bias=None, market='forex', key_levels=[])
    note = [route.IMAGE_READING_NOTE]
    assert route.corroborated(first, second, note, note)
    agreed = route.agreed_signal(first, second)
    assert agreed['bias'] is None and agreed['market'] is None and agreed['key_levels'] == []
    assert not route.corroborated(first, dict(second, entry_price='3632.87'), note, note)
    assert not route.corroborated(first, dict(second, take_profits=['3640.10']), note, note)
    assert not route.corroborated(first, second, note, note+['Unclear: stop_loss.'])


def test_missing_independent_entry_gets_one_unseeded_detail_reading(monkeypatch):
    import io
    from PIL import Image
    raw_image=io.BytesIO(); Image.new('RGB', (400,600), 'white').save(raw_image,'PNG')
    rows=[{'id':1,'provider':'gemini','model':'gemini'}, {'id':2,'provider':'anthropic','model':'claude'}]
    monkeypatch.setattr(route.ai_connections,'chain',AsyncMock(return_value=(rows,rows)))
    calls=[]
    async def attempt(pool,row,prompt,schema,image,mime,**kwargs):
        calls.append(row['id'])
        data={'kind':'signal','symbol':'XAUUSD','direction':'BUY','entry_price':'3500',
            'stop_loss':'3490','take_profits':['3520'],'visible_text':'3500 3490 3520',
            'chart_labels':[{'role':r,'price':p,'evidence':'Boundary tag'} for r,p in
                [('entry','3500'),('stop','3490'),('target','3520')]]}
        if len(calls)==2:
            data['entry_price']=None
            data['chart_labels']=[]
        if len(calls)==3:
            assert '3500' not in prompt and 'RIGHT HALF' in prompt
            assert Image.open(io.BytesIO(image)).size==(600,1800)
        return data, {'model':row['model']}
    monkeypatch.setattr(route.ai_connections,'attempt_once',attempt)
    provider=SimpleNamespace(free_only=False,provider_factory=None)
    item,issues=asyncio.run(route.interpret(None,provider,'XAUUSD',raw_image.getvalue(),'image/png',raw_image.getvalue()))
    assert calls==[1,2,2] and not issues and item['entry_price']=='3500'
    assert item['verification_readings'][1]['view']=='magnified right-half labels'
    assert route.label_detail(b'invalid') is None


def test_partial_pipeline_preserves_verified_sl_tp_without_false_entry(monkeypatch):
    from datetime import datetime, timezone
    from signalflex.ai_standardized import machine_data

    rows = [{'id': 1, 'provider': 'gemini', 'model': 'gemini'},
            {'id': 2, 'provider': 'anthropic', 'model': 'claude'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    calls = []

    async def attempt(pool, row, *args, **kwargs):
        calls.append(row['id'])
        return {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY',
                'timeframe': 'M1', 'entry_price': '3632.77' if row['id'] == 1 else None,
                'stop_loss': '3629.11', 'take_profits': ['3640.09'],
                'visible_text': '3632.77 3632.87 3629.11 3640.09',
                'analysis': 'Untrusted recommendation at 9999',
                'risk': 'Invalid at 9999', 'headline': 'Buy at 9999',
                'chart_labels': [{'role': r, 'price': p, 'evidence': 'Visible chart tag'}
                                 for r, p in [('entry', '3632.77'), ('current', '3632.87'),
                                              ('stop', '3629.11'), ('target', '3640.09')]
                                 if row['id'] == 1 or r != 'entry']}, {'model': row['model']}

    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    provider = SimpleNamespace(free_only=False, provider_factory=None)
    item, issues = asyncio.run(route.interpret(None, provider, 'XAUUSD 1M', b'image', 'image/png', b'image'))
    assert calls == [1, 2, 1]
    assert item['_verified_partial'] is True and issues
    assert item['entry_price'] is None
    assert item['stop_loss'] == '3629.11' and item['take_profits'] == ['3640.09']
    assert route.safe_reading(route.safe_reading(item, issues), issues) == item
    output = route.ai_analysis.standardized_compose(item, issues, 'Gold Signals VIP',
        datetime(2026, 12, 2, tzinfo=timezone.utc), source_text='XAUUSD 1M', image=True)
    assert '3629.11' in output and '3640.09' in output
    assert '3632.77' not in output and '3632.87' not in output and '9999' not in output
    assert 'BUY SIGNAL' not in output and 'MARKET VIEW' not in output
    assert 'Entry স্পষ্ট নয়' in output and 'চার্ট বিশ্লেষণ' in output
    data = machine_data(route.safe_reading(item, issues), issues, {})
    assert data['validation_status'] == 'PARTIAL'
    assert data['classification'] == 'UNVERIFIED SIGNAL'
    assert data['entry_minimum'] is None and data['entry_maximum'] is None
    assert data['stop_loss'] == '3629.11' and data['take_profits'] == ['3640.09']
    assert data['missing_fields'] == ['entry_price']


def test_provider_cannot_supply_trusted_partial_marker():
    raw = {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY',
           'entry_price': '9999', 'stop_loss': '9998', 'take_profits': ['99999'],
           '_verified_partial': True, 'partial_fields': ['entry_price'],
           'verification_status': 'partial', 'missing_fields': []}
    cleaned = route.ai_analysis.clean(raw)
    assert '_verified_partial' not in cleaned
    assert 'partial_fields' not in cleaned
    safe = route.safe_reading(cleaned, ['Unknown provider issue'])
    assert safe['entry_price'] is None and safe['take_profits'] == []


def test_blind_entry_recheck_resolves_only_matching_semantic_uncertainty(monkeypatch):
    from datetime import datetime, timezone
    rows = [{'id': 1, 'provider': 'gemini', 'model': 'gemini'},
            {'id': 2, 'provider': 'anthropic', 'model': 'claude'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    calls = []
    async def attempt(pool, row, prompt, schema, image, mime, **kwargs):
        calls.append(row['id'])
        if 'entry_legible' in schema['properties']:
            assert '3632' not in prompt and '3640' not in prompt
            assert image == b'full chart'
            return {'entry_price': '3632.77', 'current_price': '3632.87',
                    'entry_legible': True, 'distinct_from_current': True,
                    'evidence': 'Grey shared boundary tag, distinct from teal countdown quote'}, {'model': row['model']}
        return {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY', 'timeframe': 'M1',
                'entry_price': '3632.77', 'stop_loss': '3629.11', 'take_profits': ['3640.09'],
                'visible_text': '3632.77 3632.87 3629.11 3640.09',
                'uncertain_fields': ['entry_price — tag overlaps current quote'] if row['id'] == 2 else [],
                'chart_labels': [{'role': r, 'price': p, 'evidence': 'Explicit boundary tag'} for r,p in
                    [('entry','3632.77'),('current','3632.87'),('stop','3629.11'),('target','3640.09')]]}, {'model':row['model']}
    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    provider = SimpleNamespace(free_only=False, provider_factory=None)
    item, issues = asyncio.run(route.interpret(None, provider, 'XAUUSD 1M', b'full chart', 'image/png', b'full chart'))
    assert calls == [1, 2, 2] and not issues
    assert item['entry_price'] == '3632.77' and item['entry_recheck']
    assert item['verification_readings'][1]['entry_recheck_attempt']['status'] == 'accepted'
    assert item['verification_readings'][1]['entry_recheck_attempt']['response']['current_price'] == '3632.87'
    output = route.ai_analysis.standardized_compose(item, issues, 'TEST', datetime.now(timezone.utc), image=True)
    assert all(v in output for v in ('BUY SIGNAL','3632.77','3629.11','3640.09','1:2'))
    assert '3632.87' not in output and 'Check:' not in output
    assert 'Entry-এর নিচে SL' in output


def test_uncertainty_reason_is_not_truncated_before_explanation():
    reason = 'entry_price — grey tag reads 3632.77 but current quote partly overlaps it'
    assert route.ai_analysis.clean({'uncertain_fields': [reason]})['uncertain_fields'] == [reason]


def _uncertain_entry_negative_reading(uncertain):
    return {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY', 'timeframe': 'M1',
            'entry_price': '3632.77', 'stop_loss': '3629.11', 'take_profits': ['3640.09'],
            'visible_text': '3632.77 3632.87 3629.11 3640.09',
            'uncertain_fields': ['entry_price'] if uncertain else [],
            'chart_labels': [{'role': role, 'price': price, 'evidence': 'Explicit boundary tag'}
                             for role, price in [('entry', '3632.77'), ('current', '3632.87'),
                                                 ('stop', '3629.11'), ('target', '3640.09')]]}


def test_blind_entry_negative_answers_preserve_uncertainty_and_are_bounded(monkeypatch):
    from datetime import datetime, timezone

    rows = [{'id': 1, 'provider': 'gemini', 'model': 'gemini'},
            {'id': 2, 'provider': 'anthropic', 'model': 'claude'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    for outcome in ('unreadable', 'mismatch', 'provider_error'):
        calls = []
        async def attempt(pool, row, prompt, schema, image, mime, **kwargs):
            narrow = 'entry_legible' in schema['properties']
            calls.append((row['id'], narrow))
            if narrow:
                assert '3632' not in prompt and image == b'full chart'
                if outcome == 'provider_error':
                    raise ProviderUnavailable('Provider temporarily unavailable')
                return {'entry_price': '3632.78' if outcome == 'mismatch' else '3632.77',
                        'current_price': '3632.87', 'entry_legible': outcome != 'unreadable',
                        'distinct_from_current': True,
                        'evidence': 'Grey boundary label'}, {'model': row['model']}
            return _uncertain_entry_negative_reading(row['id'] == 2), {'model': row['model']}

        monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
        provider = SimpleNamespace(free_only=False, provider_factory=None)
        item, issues = asyncio.run(route.interpret(None, provider, 'XAUUSD 1M',
                                                  b'full chart', 'image/png', b'full chart'))
        assert calls == [(1, False), (2, False), (2, True), (1, False)], outcome
        assert issues and not item.get('entry_recheck'), outcome
        readings = item['verification_readings']
        claude_reading = next(reading for reading in readings if reading['provider'] == 'claude')
        assert claude_reading['uncertain_fields'] == ['entry_price'], outcome
        assert not claude_reading.get('entry_recheck'), outcome
        diagnostic = claude_reading['entry_recheck_attempt']
        if outcome == 'provider_error':
            assert diagnostic == {'status': 'error', 'error_class': 'ProviderUnavailable'}
        else:
            assert diagnostic['status'] == 'rejected'
            assert diagnostic['response']['entry_price'] == ('3632.78' if outcome == 'mismatch' else '3632.77')
            assert diagnostic['response']['entry_legible'] is (outcome != 'unreadable')
        safe = route.safe_reading(item, issues)
        assert safe['entry_price'] is None, outcome
        output = route.ai_analysis.standardized_compose(item, issues, 'TEST',
                    datetime.now(timezone.utc), source_text='XAUUSD 1M', image=True)
        assert 'BUY SIGNAL' not in output and '3632.77' not in output, outcome


def test_blind_entry_recheck_requires_a_different_provider_family(monkeypatch):
    rows = [{'id': 1, 'provider': 'anthropic', 'model': 'claude-one'},
            {'id': 2, 'provider': 'custom', 'model': 'claude-two'}]
    monkeypatch.setattr(route.ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
    monkeypatch.setattr(route, 'route', lambda configured: rows)
    calls = []
    async def attempt(pool, row, prompt, schema, image, mime, **kwargs):
        assert 'entry_legible' not in schema['properties']
        calls.append(row['id'])
        return _uncertain_entry_negative_reading(True), {'model': row['model']}
    monkeypatch.setattr(route.ai_connections, 'attempt_once', attempt)
    provider = SimpleNamespace(free_only=False, provider_factory=None)
    item, issues = asyncio.run(route.interpret(None, provider, 'XAUUSD 1M',
                                              b'full chart', 'image/png', b'full chart'))
    assert calls == [1, 2] and issues
    assert item['uncertain_fields'] == ['entry_price']
    assert route.safe_reading(item, issues)['entry_price'] is None


def test_entry_recheck_diagnostics_whitelist_and_bound_response_values():
    response = {'entry_price': '3' * 1000, 'current_price': {'secret': 'never serialize'},
                'entry_legible': True, 'distinct_from_current': False,
                'evidence': 'x' * 1000, 'api_key': 'secret', 'headers': {'Authorization': 'secret'}}
    diagnostic = route.entry_attempt_diagnostic(response, False)
    assert diagnostic['status'] == 'rejected'
    assert set(diagnostic['response']) == {'entry_price', 'current_price', 'entry_legible',
                                          'distinct_from_current', 'evidence'}
    assert len(diagnostic['response']['entry_price']) == 80
    assert len(diagnostic['response']['evidence']) == 500
    assert diagnostic['response']['current_price'] is None
    assert 'secret' not in str(diagnostic)
    assert route.entry_attempt_diagnostic({'entry_legible': False}, False)['response'] == {'entry_legible': False}
    assert route.entry_attempt_diagnostic(None, False)['response'] == {}
