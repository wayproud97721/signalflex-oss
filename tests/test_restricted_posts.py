"""Offline fixtures for protected sources. Never use a real Telegram client."""
import asyncio
from datetime import datetime, timezone
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncpg
import pytest
from telethon import types

from signalflex import ai_analysis, ai_connections, ai_engine, ai_review_route, ai_standardized
from signalflex import restricted_posts as policy
from signalflex.ai_provider import ProviderUnavailable
from signalflex.migrate import migrate

PEER = -1000000000034
DATE = datetime(2026, 12, 12, 15, 19, tzinfo=timezone.utc)


@pytest.mark.parametrize('text', ['should I buy gold?', 'my SL hit lol', 'আজ গোল্ড কিনবো কি?',
    'আমার SL হিট হাহা', 'শুভ সকাল', 'Good morning everyone!', '👏', 'Sticker'])
def test_plain_member_chat_dropped_before_model(text):
    assert policy.drop_reason(text, False, False)
    assert not policy.drop_reason(text, True, False)
    assert not policy.drop_reason(text, False, True)  # image may be a chart


@pytest.mark.parametrize('text', ['Gold BUY 2500 SL 2490 TP 2530', 'SL hit', 'TP2 hit +120 pips',
    'Wait for rejection', 'Sell zone 2340 – 2350', 'সুদের হার কমেছে', 'গোল্ড বাই ২৫০০ স্টপ ২৪৮০'])
def test_member_market_content_reaches_classifier(text):
    assert not policy.drop_reason(text, False, False)


def test_channel_anonymous_creator_admin_member_and_unknown(monkeypatch):
    async def run():
        clock = [0]
        monkeypatch.setattr(policy, 'monotonic', lambda: clock[0])
        users = [SimpleNamespace(id=i, participant=object.__new__(cls))
                 for i, cls in enumerate((types.ChannelParticipantCreator, types.ChannelParticipantAdmin,
                                          types.ChannelParticipant), 1)]
        client = SimpleNamespace(get_participants=AsyncMock(return_value=users))
        async def role(sender=None, **kw):
            return await policy.trusted_sender(client, PEER, SimpleNamespace(from_id=sender), **kw)
        assert await role(broadcast=True)
        assert await role(types.PeerChannel(34))
        assert not await role(types.PeerChannel(35))
        assert not await role()
        assert await role(types.PeerUser(1))
        assert await role(types.PeerUser(2))
        assert not await role(types.PeerUser(3))
        assert client.get_participants.await_count == 1
        client.get_participants.side_effect = RuntimeError('permissions unknown')
        clock[0] += 601
        assert not await role(types.PeerUser(1))
        assert client.get_participants.await_count == 2
    asyncio.run(run())


def test_news_is_a_paraphrased_non_order():
    text = 'The central bank made its interest rate decision today.'
    item = ai_analysis.clean({'kind': 'news', 'headline': 'সুদের হার নিয়ে কেন্দ্রীয় ব্যাংকের সিদ্ধান্ত',
                              'direction': 'BUY', 'entry_price': '130'}, source_text=text)
    assert item['classification'] == 'MARKET NEWS'
    out = ai_analysis.compose(item, [], 'Sample', DATE, delivery=True, source_text=text)
    assert '📰 MARKET NEWS' in out and 'সুদের হার' in out
    assert '130' not in out and 'BUY' not in out and text not in out
    assert out.endswith('📡 Sample · 12 Dec, 9:19 PM')
    assert text not in ai_analysis.compose(dict(item, headline=text), [], 'Sample', DATE, delivery=True, source_text=text)


def test_signal_includes_all_checked_annotations_and_only_explicit_wait():
    text = ('XAUUSD BUY 2500-2501 SL 2489 TP 2510 TP 2520. Demand 2495, supply 2509, support 2491, '
            'resistance 2530, buy zone 2496-2497, sell zone 2535-2536, levels 2521. '
            'Wait for rejection from the zone, then enter.')
    zones = [('Entry', '2500', '2501'), ('demand', '2495', None), ('supply', '2509', None),
             ('support', '2491', None), ('resistance', '2530', None),
             ('buy zone', '2496', '2497'), ('sell zone', '2535', '2536')]
    item = ai_analysis.clean(dict(kind='signal', symbol='XAUUSD', direction='BUY',
        entry_zone_low='2500', entry_zone_high='2501', stop_loss='2489', take_profits=['2510', '2520'],
        zones=[dict(label=name, low=low, high=high) for name, low, high in zones],
        key_levels=['2521']), source_text=text)
    assert ai_analysis.verify(item, source_text=text, standardized=True) == []
    body = ai_analysis.compose(item, [], 'Sample', DATE, source_text=text, delivery=True)
    assert body.count('2500 – 2501') == 1
    for name, low, high in zones[1:]:
        assert body.index(name + ': ' + low) > body.index('TP2:')
    assert 'Levels: 2521' in body
    assert '⏳ Wait: rejection from the zone, then enter' in body
    assert not ai_analysis.waiting_instruction('No waiting. Do not wait for rejection.')
    assert ai_analysis.waiting_instruction('কনফার্মেশনের জন্য অপেক্ষা করুন') == '⏳ Wait: confirmation'
    assert '⏳' not in ai_analysis.compose(item, [], 'Sample', DATE, delivery=True)
    invalid = dict(item, key_levels=['9999'])
    issues = ai_analysis.verify(invalid, source_text=text)
    assert issues and not ai_review_route.safe_reading(invalid, issues)['key_levels']


def test_only_independently_read_chart_wait_is_used():
    first = dict(kind='signal', visible_text='WAIT FOR CONFIRMATION')
    second = dict(first, visible_text='WAIT FOR CONFIRMATION')
    assert ai_review_route.agreed_signal(first, second)['_chart_wait'] == '⏳ Wait: confirmation'
    assert '_chart_wait' not in ai_review_route.agreed_signal(first, dict(second, visible_text=''))


def test_openrouter_only_and_two_image_reads(monkeypatch):
    async def run():
        rows = [dict(id=i, provider=p, model=m) for i, (p, m) in enumerate([
            ('anthropic', 'other'), ('openrouter', 'paid'), ('custom', 'wrong:free'),
            ('openrouter', 'sample/vision:free')])]
        assert not policy.free_openrouter(dict(rows[-1], base_url='https://example.test'))
        assert policy.free_openrouter(dict(rows[-1], model='openrouter/free'))
        monkeypatch.setattr(ai_connections, 'chain', AsyncMock(return_value=(rows, rows)))
        attempt = AsyncMock(return_value=({'kind': 'analysis'}, {'model':'sample/vision:free'}))
        monkeypatch.setattr(ai_connections, 'attempt_once', attempt)
        provider = policy.FreeRouter(None)
        await ai_review_route.interpret(None, provider, 'Gold', b'x', 'image/png', b'x')
        assert [c.args[1]['id'] for c in attempt.await_args_list] == [3, 3]
        attempt.reset_mock()
        monkeypatch.setattr(ai_connections, 'chain', AsyncMock(return_value=(rows[:-1], rows[:-1])))
        with pytest.raises(ProviderUnavailable):
            await provider.generate_json('ignored', 'sample', {})
        with pytest.raises(ProviderUnavailable):
            await ai_review_route.interpret(None, provider, 'Gold', None, None, None)
        attempt.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_group_gate_privacy_main_only_and_heartbeat(monkeypatch):
    from tests.test_ai_source_revisions import Client
    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=3)
        peer = -1000000000000 - uuid4().int % 1000000000
        source = await pool.fetchrow("""INSERT INTO sources(title,telegram_peer_id,enabled,copying_restricted,ai_analysis)
            VALUES('Sample',$1,false,true,true) RETURNING *""", peer)
        sid = source['id']
        config = dict(ai_engine.DEFAULTS, standardized_output=True)
        client = Client(peer)
        client.get_participants = AsyncMock(return_value=[])
        try:
            assert not await ai_analysis.poll_source(pool, client, source, config=config)
            for i, text in enumerate(('should I buy gold?', 'my SL hit lol', 'Not part of this market',
                                      'Gold SELL 2700 SL 2710 TP 2690', 'শুভ সকাল'), 1):
                post = client.post(i, text)
                post.from_id = post.peer_id if i == 5 else types.PeerUser(1)
                if i == 4:
                    post.reply_to = SimpleNamespace(reply_to_msg_id=2)
            assert await ai_analysis.poll_source(pool, client, source, config=config) == 3
            assert await pool.fetchval('SELECT count(*) FROM ai_source_drops WHERE source_id=$1', sid) == 2
            assert await pool.fetchval('SELECT last_message_id FROM ai_source_checkpoints WHERE source_id=$1', sid) == 5
            rows = await pool.fetch('SELECT * FROM ai_jobs WHERE source_id=$1 ORDER BY id', sid)
            assert [r['telegram_message_id'] for r in rows] == [3, 4, 5]
            assert rows[1]['source_reply_id'] == 2
            assert rows[2]['sender_trusted']
            monkeypatch.setattr(ai_engine, 'destination', AsyncMock(return_value=({}, -1, None)))
            assert not await ai_standardized.original_next(pool, lambda _: None)
            await pool.execute("UPDATE ai_jobs SET status='processing' WHERE source_id=$1", sid)
            assert await policy.reject_chat(pool, rows[0], {'kind':'other'}, [])
            rejected = await pool.fetchrow('SELECT * FROM ai_jobs WHERE id=$1', rows[0]['id'])
            assert rejected['status'] == 'rejected' and not rejected['input_text'] and not rejected['image']
            assert await pool.fetchval('SELECT count(*) FROM ai_source_drops WHERE source_id=$1', sid) == 3
            assert await ai_engine.process(pool, rows[2], config, None) == 'approved'
            assert await pool.fetchval("SELECT output_text LIKE '%সাধারণ বার্তা%' FROM ai_jobs WHERE id=$1", rows[2]['id'])
            await pool.execute("UPDATE ai_source_checkpoints SET last_polled_at=now()-interval '3 minutes' WHERE source_id=$1",sid)
            async with pool.acquire() as conn:
                tx = conn.transaction()
                await tx.start()
                try:
                    await policy.check_heartbeats(conn)
                    query = "SELECT count(*) FROM alerts WHERE kind='ai_source_stalled' AND details->>'source_id'=$1 AND resolved_at IS NULL"
                    assert await conn.fetchval(query,str(sid)) == 1
                    # A successful empty poll is evidence of health, not a new post.
                    assert not await ai_analysis.poll_source(conn, client, source, config=config)
                    await policy.check_heartbeats(conn)
                    assert not await conn.fetchval(query,str(sid))
                finally:
                    await tx.rollback()
        finally:
            await pool.execute('DELETE FROM ai_jobs WHERE source_id=$1', sid)
            await pool.execute('DELETE FROM sources WHERE id=$1', sid)
            await pool.close()
    asyncio.run(run())


def test_main_cannot_also_be_a_copy_route(monkeypatch):
    from signalflex import delivery_bot
    async def run():
        bot = {'id': 1}
        monkeypatch.setattr(delivery_bot, 'delivery_bot_configuration', AsyncMock(return_value=bot))
        pool = SimpleNamespace(fetch=AsyncMock(return_value=[
            dict(key='destination', value='-1'),
            dict(key='delivery_bot_destination_verified', value='{"bot_id":1,"peer_id":-1}')]),
            fetchval=AsyncMock(return_value=False))
        assert await ai_engine.destination(pool) == (bot, -1, None)
        pool.fetchval.return_value = True
        assert await ai_engine.destination(pool) is None
    asyncio.run(run())


def test_restricted_saved_input_cannot_be_copied_with_attribution():
    replay = dict(origin='restricted_source', source_message_ids=[3], input_text='Gold BUY 2500\nSL 2490 TP 2520')
    assert policy.reproduces_input(replay, 'Gold BUY 2500 SL 2490 TP 2520\n📡 Sample')
    assert policy.reproduces_input(dict(replay, input_text='Good morning'), 'Good morning\n📡 Sample')
    assert not policy.reproduces_input(dict(replay, input_text='SL hit'), '🔔 SL HIT\n📡 Sample')
    assert not policy.reproduces_input(dict(origin='owner_upload', input_text='My own post'), 'My own post')


def test_untrusted_replay_has_the_same_chat_gate_as_the_original():
    async def run():
        from unittest.mock import MagicMock
        conn = SimpleNamespace(transaction=MagicMock(), execute=AsyncMock())
        pool = MagicMock()
        pool.acquire.return_value.__aenter__.return_value = conn
        job = dict(id=9, origin='restricted_source', source_message_ids=[1], source_id=2)
        assert await policy.reject_chat(pool, job, {'kind': 'other'}, [])
        assert conn.execute.await_count == 1  # scrub the replay without double-counting
        assert not await policy.reject_chat(pool, dict(job, sender_trusted=True), {'kind': 'other'}, [])
    asyncio.run(run())
