import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import asyncpg
import pytest
from cryptography.fernet import Fernet
from telethon import types
from signalflex import ai_analysis, ai_api, ai_engine
from signalflex.migrate import migrate
from tests.test_ai_engine import FakeProvider, FakeSender, add_connection

READING = {'kind': 'signal', 'symbol': 'xau/usd', 'direction': 'BUY', 'order_type': 'limit',
    'entry_zone_low': '2648', 'entry_zone_high': '2650', 'stop_loss': '2640', 'take_profits': ['2660', '2670'],
    'zones': [{'label': 'Demand zone', 'low': '2645', 'high': '2650'}, {'label': 'Resistance', 'low': '2680', 'high': None}],
    'key_levels': [], 'timeframe': 'H1', 'bias': 'bullish',
    'analysis': 'Price is pulling back into a demand area and the post expects a bounce toward the highs.',
    'visible_text': 'XAUUSD BUY LIMIT 2650-2648 SL 2640 TP 2660 TP 2670 demand 2645-2650 resistance 2680',
    'uncertain_fields': []}


def test_first_line_gives_direction_symbol_market_and_timeframe_then_limits():
    item = ai_analysis.clean({**READING, 'market': 'gold', 'risk': None})
    issues = ai_analysis.verify(item, source_text=READING['visible_text'])
    assert issues == []
    posted = datetime(2026, 11, 26, 4, 5, tzinfo=timezone.utc)
    text = ai_analysis.compose(item, issues, 'Sample channel', posted)
    lines = text.splitlines()
    assert lines == ['🟢 XAUUSD | BUY LIMIT SIGNAL', '',
        '⏱ Timeframe: 1H', '📍 Entry Zone: 2648 – 2650', '🛑 Stop Loss: 2640', '',
        '🎯 TP1: 2660 | RR 1:1.22', '🎯 TP2: 2670 | RR 1:2.33', '',
        '━━━━━━━━━━━━━━━━━━', '📡 From Source: Sample channel', '📅 Posted: 26 Nov 2026', '🕒 Time: 10:05:00 AM (BDT)']
    # No AI labels, analysis paragraph or confidence wording in the post.
    assert 'AI' not in text and 'Price is pulling back' not in text and 'CONFIDENCE' not in text
    # The provider's own wording is never posted, only the AI's analysis.
    assert READING['visible_text'] not in text


def test_concise_review_warning_and_real_reversal_risk_are_visible():
    item = ai_analysis.clean({**READING, 'take_profits': ['2660', '2699']})
    issues = ai_analysis.verify(item, source_text=READING['visible_text'])
    assert any('2699' in i for i in issues)
    text = ai_analysis.compose(item, issues, 'Sample channel', None)
    assert '⚠️ Check:' in text and '2699' in text
    risky = ai_analysis.clean({**READING, 'risk': 'Strong resistance sits just above the entry.'})
    assert '⚠️ Strong resistance sits just above the entry.' in ai_analysis.compose(risky, [], 'Sample channel', None).splitlines()
    assert ai_analysis.minutes('M5') == 5 and ai_analysis.minutes('15m') == 15 and ai_analysis.minutes('H4') == 240
    assert ai_analysis.compose(ai_analysis.clean({**READING, 'direction': 'SELL', 'symbol': 'EURUSD', 'timeframe': 'M15'}), [], 'X', None) \
        .startswith('🔴 EURUSD | SELL LIMIT SIGNAL\n\n⏱ Timeframe: 15M')


def test_analysis_is_at_most_two_short_sentences():
    rambling = ('Price is bouncing from demand. The post expects a move higher. However it is unclear whether '
        'the original image is unchanged.')
    item = ai_analysis.clean({**READING, 'analysis': rambling})
    assert item['analysis'] == 'Price is bouncing from demand. The post expects a move higher.'
    item = ai_analysis.clean({**READING, 'analysis': 'word ' * 80})
    assert len(item['analysis']) <= ai_analysis.NOTE_LIMIT and item['analysis'].endswith('…')


def test_inconsistent_direction_is_flagged_not_fixed():
    item = ai_analysis.clean({**READING, 'stop_loss': '2660', 'visible_text': READING['visible_text'] + ' 2660'})
    issues = ai_analysis.verify(item)
    assert any('Stop loss is not below' in i for i in issues) and item['stop_loss'] == '2660'


def test_stale_and_album_grouping():
    now = datetime(2026, 11, 26, 5, tzinfo=timezone.utc)
    assert ai_analysis.is_stale(now - timedelta(minutes=61), 60, now)
    assert not ai_analysis.is_stale(now - timedelta(minutes=59), 60, now)
    msg = lambda i, g=None, age=60: SimpleNamespace(id=i, grouped_id=g, date=now - timedelta(seconds=age))
    posts, complete = ai_analysis.group_posts([msg(1), msg(2, 9), msg(3, 9), msg(4)], now)
    assert [[m.id for m in p] for p in posts] == [[1], [2, 3], [4]] and complete
    posts, complete = ai_analysis.group_posts([msg(1), msg(2, 9, age=1)], now)
    assert [[m.id for m in p] for p in posts] == [[1]] and not complete


class FakeClient:
    """A Telethon client that knows one restricted channel."""
    def __init__(self, peer, messages):
        self.peer, self.messages = peer, messages

    async def get_messages(self, peer, limit=1):
        return sorted(self.messages, key=lambda m: -m.id)[:limit]

    async def iter_messages(self, peer, min_id, reverse, limit):
        for message in sorted(self.messages, key=lambda m: m.id):
            if message.id > min_id:
                yield message

    async def get_entity(self, peer):
        return SimpleNamespace(creator=getattr(self, 'creator', False), broadcast=True, admin_rights=None)

    async def download_media(self, message, file=bytes):
        return b'\xff\xd8\xff' + str(message.id).encode()


def post(peer, message_id, text, photo=False, noforwards=True):
    return SimpleNamespace(id=message_id, message=text, grouped_id=None, noforwards=noforwards,
        date=datetime.now(timezone.utc) - timedelta(seconds=30),
        peer_id=types.PeerChannel(int(str(peer)[4:])), photo=object() if photo else None, document=None,
        media=SimpleNamespace(ttl_seconds=None), file=SimpleNamespace(size=100))


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_restricted_source_post_becomes_an_analysis_in_the_private_group(monkeypatch):
    monkeypatch.setenv('SESSION_ENCRYPTION_KEY', Fernet.generate_key().decode())

    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=3)
        saved = {r['key']: r['value'] for r in await pool.fetch('SELECT key,value FROM app_settings')}
        tag = uuid.uuid4().hex[:8]
        peer = -1001234567890
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=pool, ai_wake=asyncio.Event())),
            state=SimpleNamespace(principal={'id': None, 'role': 'owner', 'email': 'owner@example.test'}))
        try:
            await pool.execute('''DELETE FROM app_settings WHERE key IN ('ai_config','ai_runtime','external_effects_suspended',
                'delivery_bot','destination','destination_thread_id','delivery_bot_destination_verified')''')
            await pool.execute('DELETE FROM ai_connections')
            await add_connection(request)
            await ai_api.put_settings(ai_api.AISettingsInput(enabled=True), request)
            account = await pool.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES($1,'ref') RETURNING id", 'acct' + tag)
            source = await pool.fetchval("""INSERT INTO sources(title,telegram_peer_id,enabled,copying_restricted)
                VALUES('Sample channel',$1,false,true) RETURNING id""", peer)
            await pool.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2)', account, source)

            # A newly added restricted source is on by default (same rules for every source);
            # the owner can switch it off, and switching it back on needs the own-use confirmation.
            listed = (await ai_api.analysis_sources(request))['sources']
            assert [s['ai_analysis'] for s in listed if s['id'] == source] == [True]
            await ai_api.toggle_analysis_source(source, ai_api.SourceToggle(enabled=False), request)
            with pytest.raises(Exception):
                await ai_api.toggle_analysis_source(source, ai_api.SourceToggle(enabled=True), request)
            await ai_api.toggle_analysis_source(source, ai_api.SourceToggle(enabled=True, confirm_own_use=True), request)

            client = FakeClient(peer, [post(peer, 10, 'old post')])
            clients = {'acct' + tag: client}
            # First round starts at the newest post: no history flood.
            assert await ai_analysis.poll_once(pool, clients) == 0
            assert await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE source_id=$1', source) == 0
            client.messages += [post(peer, 11, 'XAUUSD BUY LIMIT 2650-2648 SL 2640 TP 2660 TP 2670', photo=True),
                post(peer, 12, 'Good morning traders')]
            woke = []
            assert await ai_analysis.poll_once(pool, clients, lambda: woke.append(1)) == 2 and woke
            assert await ai_analysis.poll_once(pool, clients) == 0  # each post is queued once

            provider = FakeProvider([READING, READING, {**READING, 'kind': 'other', 'zones': [], 'analysis': ''}])
            assert await ai_engine.step(pool, provider_factory=lambda c: provider)
            assert await ai_engine.step(pool, provider_factory=lambda c: provider)
            jobs = await pool.fetch('SELECT * FROM ai_jobs WHERE source_id=$1 ORDER BY telegram_message_id', source)
            assert [j['status'] for j in jobs] == ['approved', 'rejected'] and provider.calls == 3
            # Stored source image accompanies the analysis regardless of channel ownership.
            assert jobs[0]['method'] == 'ai_analysis' and jobs[0]['output_kind'] == 'analysis_image'
            assert not jobs[0]['own_channel']

            from signalflex.secrets import encrypt
            await pool.execute("""INSERT INTO app_settings(key,value) VALUES('delivery_bot',$1),('destination','-1005550'),
                ('delivery_bot_destination_verified',$2) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value""",
                encrypt(json.dumps({'token': '1:x', 'id': 42})), json.dumps({'bot_id': 42, 'peer_id': -1005550}))
            await pool.execute('UPDATE ai_jobs SET next_attempt_at=now() WHERE source_id=$1', source)
            sender = FakeSender()
            assert await ai_engine.deliver_next(pool, lambda b: sender)
            assert len(sender.sent) == 1 and sender.sent[0][0] == 'photo'
            assert sender.sent[0][3] == b'\xff\xd8\xff1'  # stored JPEG, not a generated chart
            text = sender.sent[0][2]
            assert text.startswith('🟢 XAUUSD | BUY LIMIT SIGNAL') and '📡 From Source: Sample channel' in text and 'TP2: 2670' in text and '(BDT)' in text
            assert not await ai_engine.deliver_next(pool, lambda b: sender)
            # The owner can post a delivered analysis again in the current format, even when it is old.
            await pool.execute("UPDATE ai_jobs SET posted_at=now()-interval '5 hours' WHERE id=$1", jobs[0]['id'])
            assert (await ai_api.resend(jobs[0]['id'], request))['status'] == 'approved'
            assert await ai_engine.deliver_next(pool, lambda b: sender)
            assert sender.sent[-1][0] == 'photo' and sender.sent[-1][2].startswith('🟢 XAUUSD | BUY LIMIT SIGNAL')

            # The owner's own channel: the original image goes with the analysis.
            client.creator = True
            client.messages.append(post(peer, 20, 'XAUUSD BUY LIMIT 2650-2648 SL 2640 TP 2660 TP 2670', photo=True))
            assert await ai_analysis.poll_once(pool, clients) == 1
            assert await pool.fetchval('SELECT ai_own_channel FROM sources WHERE id=$1', source)
            assert await ai_engine.step(pool, provider_factory=lambda c: FakeProvider([READING, READING]))
            own = await pool.fetchrow('SELECT * FROM ai_jobs WHERE source_id=$1 AND telegram_message_id=20', source)
            assert own['own_channel'] and own['output_kind'] == 'analysis_image' and own['status'] == 'approved'
            assert await ai_engine.deliver_next(pool, lambda b: sender)
            assert sender.sent[-1][0] == 'photo' and sender.sent[-1][3] == b'\xff\xd8\xff2'
            client.creator = False
            # Images never pile up: a finished job's image is erased after a few hours; text stays for 24 h.
            await pool.execute("UPDATE ai_jobs SET updated_at=now()-interval '7 hours' WHERE id=$1", own['id'])
            await ai_engine.prune(pool)
            kept = await pool.fetchrow('SELECT image, input_text FROM ai_jobs WHERE id=$1', own['id'])
            assert kept['image'] is None and kept['input_text']

            # Raw input is erased after 24 hours; a stale post is never sent.
            await pool.execute("UPDATE ai_jobs SET updated_at=now()-interval '25 hours' WHERE source_id=$1", source)
            await ai_engine.prune(pool)
            assert await pool.fetchval('SELECT count(*) FROM ai_jobs WHERE source_id=$1 AND (image IS NOT NULL OR input_text IS NOT NULL)', source) == 0
            client.messages.append(post(peer, 21, 'XAUUSD SELL 2700 SL 2710'))
            assert await ai_analysis.poll_once(pool, clients) == 1
            await pool.execute("UPDATE ai_jobs SET posted_at=now()-interval '2 hours' WHERE telegram_message_id=21 AND source_id=$1", source)
            assert await ai_engine.step(pool, provider_factory=lambda c: FakeProvider([]))
            assert await pool.fetchval('SELECT status FROM ai_jobs WHERE telegram_message_id=21 AND source_id=$1', source) == 'failed'

            # Switched off: nothing more is read.
            await ai_api.toggle_analysis_source(source, ai_api.SourceToggle(enabled=False), request)
            client.messages.append(post(peer, 22, 'more'))
            assert await ai_analysis.poll_once(pool, clients) == 0
        finally:
            await pool.execute("DELETE FROM alerts WHERE kind LIKE 'ai\\_%'")
            await pool.execute('DELETE FROM ai_jobs')
            await pool.execute('DELETE FROM account_sources WHERE source_id IN (SELECT id FROM sources WHERE telegram_peer_id=$1)', peer)
            await pool.execute('DELETE FROM sources WHERE telegram_peer_id=$1', peer)
            await pool.execute("DELETE FROM accounts WHERE label=$1", 'acct' + tag)
            await pool.execute('DELETE FROM app_settings')
            for key, value in saved.items():
                await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2)', key, value)
            await pool.close()
    asyncio.run(scenario())


def test_missing_values_are_not_doubts_and_trade_updates_are_labelled():
    raw = {**READING, 'kind': 'update', 'direction': None, 'order_type': None, 'entry_zone_low': None,
        'entry_zone_high': None, 'stop_loss': None, 'take_profits': ['2660'], 'zones': [], 'bias': None,
        'uncertain_fields': ['direction', 'entry_price', 'stop_loss', 'take_profits']}
    item = ai_analysis.clean(raw)
    issues = ai_analysis.verify(item, source_text=READING['visible_text'])
    # Only take_profits was filled in and doubted; missing fields do not count.
    assert issues == ['Unclear: take_profits.']
    text = ai_analysis.compose(item, issues, 'Gold Signals VIP', None)
    assert text.startswith('🔔 XAUUSD | TRADE UPDATE\n') and '📡 From Source: Gold Signals VIP' in text and 'RR' not in text


def test_large_images_are_shrunk_for_the_ai_only():
    import io
    from PIL import Image
    big = io.BytesIO()
    Image.new('RGB', (3200, 1800), (20, 30, 40)).save(big, 'PNG')
    small, mime = ai_engine.for_ai(big.getvalue(), 'image/png')
    assert mime == 'image/jpeg' and max(Image.open(io.BytesIO(small)).size) == ai_engine.AI_IMAGE_SIDE
    tiny = io.BytesIO()
    Image.new('RGB', (800, 600)).save(tiny, 'PNG')
    assert ai_engine.for_ai(tiny.getvalue(), 'image/png') == (tiny.getvalue(), 'image/png')
    assert ai_engine.for_ai(None, None) == (None, None)


def test_own_channel_image_is_upscaled_when_small():
    import io
    from PIL import Image
    small = io.BytesIO()
    Image.new('RGB', (600, 400)).save(small, 'JPEG')
    assert Image.open(io.BytesIO(ai_engine.upscaled(small.getvalue()))).size == (1200, 800)
    assert ai_engine.upscaled(b'not an image') == b'not an image'


def test_clean_takes_prices_out_of_level_objects():
    # Claude through an OpenAI-compatible gateway answered key_levels with objects / their text form.
    raw = {'kind': 'analysis', 'symbol': 'XAUUSD', 'analysis': 'x', 'visible_text': '',
        'key_levels': [{'label': 'upper resistance', 'price': '3,581.30'},
            "{'label': 'current price', 'price': '3,586.40'}", '3,577.00', {'label': 'no price'}],
        'take_profits': [{'price': '3590'}], 'stop_loss': {'value': '3570'},
        'zones': [{'label': 'resistance zone', 'low': '3,576.00', 'high': '3,578.00'}]}
    item = ai_analysis.clean(raw)
    assert item['key_levels'] == ['3,581.30', '3,586.40', '3,577.00']
    assert item['take_profits'] == ['3590'] and item['stop_loss'] == '3570'
    assert item['zones'][0]['low'] == '3,576.00'


def test_owner_admin_of_group_counts_as_own_channel():
    class Client:
        def __init__(self, entity):
            self.entity = entity

        async def get_entity(self, peer):
            if self.entity is None:
                raise ValueError('lookup failed')
            return self.entity
    run = lambda e: asyncio.run(ai_analysis.owns_channel(Client(e), 1))
    assert run(SimpleNamespace(creator=False, broadcast=False, admin_rights=SimpleNamespace(post_messages=False)))
    assert run(SimpleNamespace(creator=True, broadcast=True, admin_rights=None))
    assert run(SimpleNamespace(creator=False, broadcast=True, admin_rights=None)) is False
    assert run(None) is None


@pytest.mark.parametrize('direction', ['BUY', 'SELL', None])
def test_signal_fields_explicit_and_source_precedes_time(direction):
    item = {'kind': 'signal', 'direction': direction, 'symbol': 'XAUUSD'}
    text = ai_analysis.compose(item, [], 'Sample source', None)
    assert text.endswith('📡 From Source: Sample source')
    # Missing values are left out, never padded with placeholder lines.
    assert 'Not Provided' not in text and 'Timeframe' not in text and 'Stop Loss' not in text
    assert text.startswith(('🟢 XAUUSD | BUY SIGNAL' if direction == 'BUY' else '🔴 XAUUSD | SELL SIGNAL') if direction else '⚪ XAUUSD | SIGNAL')


def test_model_visible_text_cannot_validate_invented_text_only_prices():
    item = ai_analysis.clean({'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY',
        'entry_price': '9999', 'stop_loss': '9990', 'take_profits': ['10010'],
        'visible_text': 'BUY 9999 SL 9990 TP 10010'})
    issues = ai_analysis.verify(item, source_text='BUY XAUUSD 3500 SL 3490 TP 3510')
    assert len(issues) == 3
    assert all('was not found in the post' in issue for issue in issues)


def test_image_reading_agreement_is_not_independent_price_verification():
    item = ai_analysis.clean(READING)
    issues = ai_analysis.verify(item, source_text='XAUUSD BUY LIMIT', check=item, image=True)
    assert issues == ['Image-only prices rely on AI reading; verify them against the original image.']
    assert not any('was not found' in issue for issue in issues)
    output = ai_analysis.compose(item, issues, 'Sample channel', None)
    assert '⚠️ Check: image-only prices, compare with original' in output
    assert 'Prices match' not in output


@pytest.mark.parametrize('field,value', [
    ('zones', [{'label': 'Supply', 'low': '2645', 'high': '2650'}]),
    ('zones', [{'label': 'Demand zone', 'low': '2645', 'high': '2651'}]),
    ('key_levels', ['2655']),
    ('order_type', 'stop'),
    ('timeframe', 'H4'),
    ('direction', 'SELL'),
    ('bias', 'bearish'),
])
def test_second_reading_checks_every_structured_chart_field(field, value):
    item = ai_analysis.clean(READING)
    check = ai_analysis.clean({**READING, field: value})
    issues = ai_analysis.verify(item, source_text=READING['visible_text'], check=check, image=True)
    assert any('Two readings' in issue and field in issue for issue in issues)


def test_equivalent_timeframes_and_unordered_zones_levels_agree():
    item = ai_analysis.clean({**READING, 'key_levels': ['2645', '2680']})
    check = ai_analysis.clean({**READING, 'timeframe': '60m', 'key_levels': ['2680.0', '2645.00'],
        'zones': list(reversed(READING['zones']))})
    assert ai_analysis.comparable(item) == ai_analysis.comparable(check)
    reordered_targets = ai_analysis.clean({**READING, 'take_profits': ['2670', '2660']})
    assert ai_analysis.comparable(item)['take_profits'] != ai_analysis.comparable(reordered_targets)['take_profits']


def test_risk_reward_and_tp_numbering_follow_the_post():
    base = {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY', 'order_type': None, 'timeframe': 'M5',
        'entry_zone_low': '2650.00', 'entry_zone_high': '2652.00', 'stop_loss': '2646.00',
        'take_profits': ['2656.00', '2661.00', '2666.00']}
    posted = datetime(2026, 11, 26, 19, 30, tzinfo=timezone.utc)
    assert ai_analysis.compose(base, [], 'Gold Signals VIP', posted) == """🟢 XAUUSD | BUY SIGNAL

⏱ Timeframe: 5M
📍 Entry Zone: 2650.00 – 2652.00
🛑 Stop Loss: 2646.00

🎯 TP1: 2656.00 | RR 1:1
🎯 TP2: 2661.00 | RR 1:2
🎯 TP3: 2666.00 | RR 1:3

━━━━━━━━━━━━━━━━━━
📡 From Source: Gold Signals VIP
📅 Posted: 27 Nov 2026
🕒 Time: 01:30:00 AM (BDT)"""
    sell = {**base, 'direction': 'SELL', 'timeframe': 'H4', 'entry_zone_low': None, 'entry_zone_high': None,
        'entry_price': '2671.00', 'stop_loss': '2675.00', 'take_profits': ['2665.00']}
    text = ai_analysis.compose(sell, [], 'Gold Signals VIP', posted)
    assert text.startswith('🔴 XAUUSD | SELL SIGNAL\n\n⏱ Timeframe: 4H\n📍 Entry: 2671.00\n')
    assert '🎯 Take Profit: 2665.00 | RR 1:1.5' in text and 'TP1' not in text
    # Wrong-side or missing levels: no ratio is invented.
    assert 'RR' not in ai_analysis.compose({**base, 'stop_loss': '2660'}, [], 'X', None)
    assert 'RR' not in ai_analysis.compose({**base, 'stop_loss': None}, [], 'X', None)
    assert 'RR' not in ai_analysis.compose({**base, 'kind': 'update'}, [], 'X', None)
    assert ai_analysis.risk_reward({**base, 'take_profits': ['2656', '2640']}) == ['1:1', None]


def test_chart_read_values_get_one_footnote_and_chatter_is_recognised():
    from signalflex.chatter_cleanup import is_signal_related
    item = {'kind': 'signal', 'symbol': 'XAUUSD', 'direction': 'BUY', 'timeframe': 'M15',
        'entry_price': '2650', 'stop_loss': '2640', 'take_profits': ['2670']}
    text = ai_analysis.compose(item, ['Image-only prices rely on AI reading; verify them against the original image.'],
        'X', None, source_text='Gold buy now', image=True)
    assert text.endswith('বিশেষ দ্রষ্টব্য: কিছু তথ্য চার্ট দেখে AI analysis করে লেখা।') and 'Check' not in text
    assert 'বিশেষ' not in ai_analysis.compose(item, [], 'X', None, source_text='XAUUSD BUY 2650 SL 2640 TP 2670 M15', image=True)
    assert 'বিশেষ' not in ai_analysis.compose(item, [], 'X', None, source_text='Gold buy now', image=False)
    for chatter in ('Good morning traders ☀️', 'Join our VIP group now!', 'How are you all?', ''):
        assert not is_signal_related(chatter, None)
    assert not is_signal_related('', '{"kind":"document","id":"1"}')  # lone sticker/file
    for signal in ('XAUUSD BUY 2650', 'TP1 hit ✅', 'Move SL to entry', 'Gold running +50 pips', 'sell now 1.0850'):
        assert is_signal_related(signal, None)
    assert is_signal_related('', '{"kind":"photo","id":"1"}')  # charts stay


def test_source_watcher_wakes_on_new_post(monkeypatch):
    async def scenario():
        polls = []

        class Client:
            handler = None
            def add_event_handler(self, handler, _event):
                self.handler = handler

        async def sources(_pool):
            return [{'telegram_peer_id': -1001}]

        async def poll(_pool, _clients, _wake):
            polls.append(1)

        monkeypatch.setattr(ai_analysis, 'enabled_sources', sources)
        monkeypatch.setattr(ai_analysis, 'poll_once', poll)
        client = Client()
        task = asyncio.create_task(ai_analysis.run_source_watcher(None, {'a': client}, interval=60))
        await asyncio.sleep(.05)
        assert len(polls) == 1 and client.handler
        await client.handler(type('E', (), {'chat_id': -999})())  # other chats do not wake it
        await asyncio.sleep(.05)
        assert len(polls) == 1
        await client.handler(type('E', (), {'chat_id': -1001})())
        await asyncio.sleep(.05)
        assert len(polls) == 2  # no 60 s wait
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(scenario())


def test_standardized_small_chart_enlargement_preserves_original():
    from PIL import Image
    import io
    from signalflex import ai_engine
    original = io.BytesIO()
    Image.new('RGB', (596, 677), 'white').save(original, 'PNG')
    data = original.getvalue()
    prepared, mime = ai_engine.for_ai(data, 'image/png', enlarge=True)
    assert mime == 'image/png'
    assert Image.open(io.BytesIO(prepared)).size == (1192, 1354)
    assert Image.open(io.BytesIO(data)).size == (596, 677)
    assert ai_engine.for_ai(data, 'image/png') == (data, 'image/png')
