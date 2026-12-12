"""Owner delivery contract. All recorded readings, timestamps and chart labels are synthetic."""
import asyncio
from datetime import datetime, timezone
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image, ImageDraw
import pytest

from signalflex import ai_analysis, ai_api, ai_connections, ai_engine, ai_review_route, ai_standardized, signal_format
from signalflex.ai_provider import ProviderUnavailable


GOLDEN = Path(__file__).parent / 'golden' / 'owner_signals'
POSTED = datetime(2026, 1, 3, 21, 4, 5, tzinfo=timezone.utc)


def case(name):
    sample = json.loads((GOLDEN / (name + '.json')).read_text('utf8'))
    expected = (GOLDEN / (name + '.txt')).read_text('utf8').removesuffix('\n')
    return sample['source_text'], sample['reading'], expected


def chart():
    picture = Image.new('RGB', (640, 360), 'white')
    canvas = ImageDraw.Draw(picture)
    canvas.text((15, 15), 'XAUUSD M5 SELL', fill='black')
    for y, label in [(70, 'SL 2402.00'), (170, 'Entry 2400.50'), (270, 'TP 2399.00')]:
        canvas.line((0, y, 500, y), fill='black')
        canvas.text((510, y), label, fill='black')
    stream = BytesIO()
    picture.save(stream, 'PNG')
    return stream.getvalue()


@pytest.mark.parametrize('name', [
    'text_only', 'entry_zone', 'multiple_targets', 'chart_only', 'close_update', 'chatter', 'unclear',
])
def test_exact_standardized_delivery(monkeypatch, name):
    text, reading, expected = case(name)
    image = chart() if name == 'chart_only' else None
    job = dict(id=1, source_label='Training Room', posted_at=POSTED, input_text=text,
               image=image, image_mime='image/png' if image else None, standardized_output=True)
    pool = SimpleNamespace(execute=AsyncMock())
    provider = ai_connections.GatewayProvider(pool)
    rows = [dict(id=1, provider='openrouter', model='vision'),
            dict(id=2, provider='anthropic', model='claude')]
    monkeypatch.setattr(ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))

    async def read(pool, row, prompt, schema, data, mime, **options):
        if image:
            assert data and mime == 'image/png'
        else:
            assert text in prompt and data is None
        return reading, {'model': row['model']}

    monkeypatch.setattr(ai_connections, 'attempt_once', read)
    result = asyncio.run(ai_engine.process(pool, job, ai_engine.DEFAULTS, provider))
    assert result == 'approved'
    args = pool.execute.await_args.args
    assert args[6] == expected
    assert 'AI Analysis' not in expected and 'confidence' not in expected.lower()
    assert 'not provided' not in expected.lower() and reading['analysis'] not in expected
    if name == 'unclear':
        assert json.loads(args[5]) and expected.count('⚠️ Check:') == 1
        assert '1.2222' not in expected
        assert json.loads(args[7])['stop_loss'] is None
    if image:
        assert len(json.loads(args[4])['verification_readings']) == 2


def test_restricted_ai_preserves_review_switch_and_suppresses_chatter(monkeypatch):
    async def run():
        from unittest.mock import MagicMock
        pool = MagicMock(execute=AsyncMock())
        pool.acquire.return_value.__aenter__.return_value = pool
        monkeypatch.setattr(ai_engine, 'raise_alert', AsyncMock())
        for name, hold, status in [('text_only', False, 'approved'), ('unclear', False, 'approved'),
                                    ('unclear', True, 'needs_review'), ('chatter', False, 'rejected')]:
            text, reading, expected = case(name)
            monkeypatch.setattr(ai_engine, 'call', AsyncMock(return_value=reading))
            job = dict(id=1, source_label='Training Room', posted_at=POSTED, input_text=text,
                       origin='restricted_source', image=None, image_mime=None, own_channel=False)
            config = dict(ai_engine.DEFAULTS, analysis_max_age_minutes=0, analysis_hold_uncertain=hold)
            assert await ai_engine.process(pool, job, config, object()) == status
            if name == 'chatter':
                assert 'input_text=NULL' in pool.execute.await_args.args[0]
                continue
            output = pool.execute.await_args.args[6]
            if name == 'text_only':
                assert output == expected
            elif name == 'unclear':
                assert output.count('⚠️ Check:') == 1
                assert 'RR ' not in output
        ai_engine.raise_alert.assert_awaited_once()
    asyncio.run(run())


def test_original_first_no_duplicate_image_and_reply_in_same_topic(monkeypatch):
    text, _, output = case('text_only')
    picture = chart()
    calls = []

    async def send(peer, payload, **options):
        assert peer == -1 and options['message_thread_id'] == 2
        calls.append((payload if 'caption' not in options else Path(payload).read_bytes(), options.get('reply_to')))
        return SimpleNamespace(id=len(calls))

    sender = SimpleNamespace(verify=AsyncMock(), send_message=send, send_file=send)
    job = dict(id=1, revision=1, source_label='Training Room', input_text=text, image=picture, image_mime='image/png')
    pool = SimpleNamespace(execute=AsyncMock(), fetchrow=AsyncMock(return_value=job))
    monkeypatch.setattr(ai_engine, 'destination', AsyncMock(return_value=({}, -1, 2)))
    assert asyncio.run(ai_standardized.original_next(pool, lambda _: sender))
    job.update(original_status='delivered', original_message_ids=[1, 2], original_peer_id=-1,
               original_thread_id=2, output_text=output)
    assert asyncio.run(ai_standardized.send_analysis(job, sender, -1, 2)) == [3]
    assert calls == [(text, None), (picture, 1), (output, 2)]


def test_resend_standardized_omits_disputed_facts_and_prose(monkeypatch):
    text, reading, expected = case('unclear')
    job = dict(standardized_output=True, original_status='delivered', source_label='Training Room',
               extraction=reading, issues=['Unclear: stop_loss.'], input_text=text, image=None, posted_at=POSTED)
    monkeypatch.setattr(ai_api, 'load', AsyncMock(return_value=job))
    monkeypatch.setattr(ai_api, 'transition', AsyncMock())
    asyncio.run(ai_api.resend(1, SimpleNamespace()))
    payload = ai_api.transition.await_args.kwargs
    assert payload['output_text'] == expected
    assert json.loads(payload['signal_data'])['stop_loss'] is None


def test_no_truncated_targets_and_no_placeholder_fields():
    _, reading, _ = case('text_only')
    item = ai_analysis.clean(dict(reading, timeframe='Not provided', entry_price=None, stop_loss=None,
                                  take_profits=[f'1.{i:05}' for i in range(300)]))
    rendered = signal_format.render(item, [], 'Training Room', POSTED, delivery=True)
    assert len(rendered) > 4000 and 'TP300: 1.00299' in rendered
    assert 'Timeframe' not in rendered and 'Stop Loss' not in rendered and 'RR ' not in rendered
    assert rendered.endswith('📡 Training Room · 4 Jan, 3:04 AM')


def test_5_second_switch_only_when_another_eligible_provider_exists(monkeypatch):
    rows = [dict(id=1, model='vision', provider='openrouter'),
            dict(id=2, model='claude', provider='anthropic')]
    calls = []

    async def chain(pool, free_only, connection_id):
        assert not free_only
        selected = [r for r in rows if connection_id is None or r['id'] == connection_id]
        return selected, selected

    async def attempt(pool, row, *args, **kwargs):
        calls.append((row['id'], kwargs['timeout']))
        if row['id'] == 1:
            raise ProviderUnavailable('busy')
        return {'kind': 'other'}, {'model': 'claude'}

    monkeypatch.setattr(ai_connections, 'chain', chain)
    monkeypatch.setattr(ai_connections, 'attempt_once', attempt)
    provider = ai_connections.GatewayProvider(None)
    asyncio.run(ai_review_route.interpret(None, provider, 'Hello', None, None, None))
    assert calls == [(1, 5), (2, 12)]
    calls.clear()
    provider.connection_id = 1
    asyncio.run(ai_review_route.interpret(None, provider, 'Hello', None, None, None))
    assert calls == [(1, 12)]
