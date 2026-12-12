"""Daily reports use only synthetic receipts and fake Telegram senders."""
import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest
from fastapi import HTTPException

from signalflex import daily_summary as daily, daily_summary_api as api, signal_ledger as ledger
from signalflex.migrate import migrate
from signalflex.signal_format import BDT

DAY = date(2048, 1, 4)
END = datetime(2048, 1, 4, 23, 59, tzinfo=BDT)
PG = pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')


def receipt(mid, text, **changes):
    return dict(dict(origin='direct', receipt_id=1000000 + mid, source_id=-1, source_title='Example',
                     telegram_message_id=mid, source_message_ids=[], source_reply_id=None,
                     destination_peer_id=-802, destination_thread_id=None, text=text, media_reference=None,
                     delivered_at=END - timedelta(hours=1) + timedelta(seconds=mid)), **changes)


def test_cutoff_catchup_and_empty_day():
    assert daily.due_date(END - timedelta(seconds=1)) is None
    assert daily.due_date(END) == DAY
    assert daily.due_date(END + timedelta(hours=2)) == DAY
    assert daily.due_date(END + timedelta(hours=2, minutes=1)) is None
    assert daily.bounds(DAY)[1] == daily.bounds(DAY + daily.DAY)[0] == END
    assert daily.render(DAY, []) == ['04-01-2048 · আজ কোনো সিগন্যাল আসেনি।']


def test_direct_album_and_only_verified_ai_levels_reach_facts():
    media = json.dumps({'kind': 'album', 'members': [
        {'message_id': 31, 'text': ''}, {'message_id': 32, 'text': 'Gold BUY 2300-2302 SL 2290 TP 2330'}]})
    item = ledger.facts(receipt(31, '', media_reference=media))
    assert item['source_message_ids'] == [31, 32] and item['zone_high'] == '2302'
    assert item['symbol'] == 'XAUUSD' and item['take_profits'] == ['2330']
    data = dict(validation_status='VALIDATED', classification='NEW SELL SIGNAL', direction='SELL',
                symbol='EURUSD', entry_minimum='1.100', entry_maximum='1.100', stop_loss='1.12',
                take_profits=['1.09', '1.08'])
    fact = ledger.facts(receipt(1, 'Private input', origin='ai', signal_data=data))
    assert fact['entry_price'] == '1.100' and fact['take_profits'] == ['1.09', '1.08']
    assert 'Private input' not in str(fact)
    for status in ['UNVERIFIED', 'PARTIAL']:
        assert ledger.facts(receipt(1, '', origin='ai',
                            signal_data=dict(data, validation_status=status)))['kind'] == 'other'


def test_events_never_mark_hypothetical_targets_as_hits():
    events, hits, pips = ledger.events_in('TP1 hit, TP2 reached, +120 pips. Move SL to entry.')
    assert events == ['tp', 'be', 'pips'] and hits == [1, 2] and pips == Decimal('120')
    assert ledger.events_in('SL hit. Trade closed. Order canceled.')[0] == ['sl', 'closed', 'cancelled']
    assert ledger.events_in("If TP1 hit, +10 pips. SL not hit. TP2 hit? Don't close.")[0] == []


def test_long_day_is_split_with_no_lost_or_repeated_signals():
    rows = [dict(ledger.facts(receipt(i, 'Gold BUY 2300 SL 2290 TP 2330')),
                 id=i, source_title='📈 Sample source') for i in range(300)]
    parts = daily.render(DAY, rows)
    assert len(parts) > 1 and all(len(s.encode('utf-16-le')) <= 8192 for s in parts)
    assert '\n'.join(parts).count('XAUUSD BUY 2300') == 300
    assert 'খোলা 300' in parts[-1]


def test_owner_only_read_only_preview_and_no_secondary_group(monkeypatch):
    async def run():
        pool = SimpleNamespace(fetch=AsyncMock(return_value=[]), fetchval=AsyncMock(side_effect=[None, None, None, 1]))
        req = SimpleNamespace(state=SimpleNamespace(principal={'role': 'member'}),
                              app=SimpleNamespace(state=SimpleNamespace(pool=pool)))
        with pytest.raises(HTTPException) as error:
            await api.preview(req)
        assert error.value.status_code == 403
        req.state.principal['role'] = 'owner'
        monkeypatch.setattr(daily.ai_engine, 'destination', AsyncMock(return_value=({'id': 3}, -802, None)))
        sender = AsyncMock()
        monkeypatch.setattr(daily, 'verified_bot', sender)
        assert len((await api.preview(req))['parts']) == 1
        assert not await daily.send_due(pool, AsyncMock(return_value=True), clock=lambda: END)
        sender.assert_not_awaited()
    asyncio.run(run())


@PG
def test_link_by_reply_before_unique_symbol_and_respect_midnight(monkeypatch):
    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            first = await ledger.insert_fact(conn, receipt(100, 'Gold BUY 2300 SL 2290 TP 2330'))
            second = await ledger.insert_fact(conn, receipt(101, 'Gold SELL 2310 SL 2320 TP 2290'))
            await ledger.insert_fact(conn, receipt(102, 'Gold TP1 hit'))
            await ledger.insert_fact(conn, receipt(103, 'Gold SL hit', source_reply_id=9999))
            await ledger.insert_fact(conn, receipt(104, 'TP2 hit', source_reply_id=101))
            await ledger.insert_fact(conn, receipt(105, 'Gold SL hit', delivered_at=END))
            await ledger.insert_fact(conn, receipt(106, 'Trade closed', source_reply_id=100,
                                                    delivered_at=END + timedelta(seconds=1)))
            rows = await conn.fetch("""SELECT signal_id FROM signal_ledger WHERE source_id=-1
                AND kind='update' ORDER BY receipt_id""")
            assert [r['signal_id'] for r in rows] == [None, None, second, first, first]
            text = '\n'.join(await daily.preview(conn, DAY, -802, None))
            assert 'TP2 হিট' in text and 'খোলা 0' in text and 'বন্ধ' not in text
            assert text.count('সংযোগ অনিশ্চিত') == 2
            following = '\n'.join(await daily.preview(conn, DAY + daily.DAY, -802, None))
            assert 'আগের সিগন্যাল' in following and 'বন্ধ' in following
            assert 'TP2 হিট' not in following
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(run())


@PG
def test_terminal_receipt_backfill_once_and_no_secondary(monkeypatch):
    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            await conn.execute("""DELETE FROM app_settings WHERE key IN ('destination','destination_thread_id');
                INSERT INTO app_settings(key,value) VALUES('destination','-2314');
                INSERT INTO sources(id,telegram_peer_id,title) OVERRIDING SYSTEM VALUE
                VALUES(-312,-2312,'Example');
                INSERT INTO messages(id,source_id,telegram_message_id,posted_at,text) OVERRIDING SYSTEM VALUE
                VALUES(-312,-312,42,now(),'Gold BUY 2300 SL 2290 TP 2310');
                INSERT INTO destination_routes(id,label,peer_id,verified_bot_id) OVERRIDING SYSTEM VALUE
                VALUES(-312,'Sample group',-2313,123);
                INSERT INTO deliveries(id,message_id,destination_peer_id,status,delivered_at,
                    destination_message_ids,routing_id) OVERRIDING SYSTEM VALUE
                VALUES(-312,-312,-2314,'delivered',now(),ARRAY[11],NULL),
                      (-313,-312,-2313,'delivered',now(),ARRAY[12],-312)""")
            await ledger.backfill(conn)
            assert await ledger.backfill(conn) == 0
            assert await conn.fetchval("SELECT count(*) FROM signal_ledger WHERE source_id=-312") == 1
            assert await conn.fetchval("SELECT symbol FROM signal_ledger WHERE source_id=-312") == 'XAUUSD'
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(run())


@PG
def test_unique_claim_under_two_workers_restart_and_uncertain_send(monkeypatch):
    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=2, max_size=4)
        sender = SimpleNamespace(expected_id=7, send_message=AsyncMock(return_value=SimpleNamespace(id=42)))
        monkeypatch.setattr(daily.ai_engine, 'destination', AsyncMock(return_value=({'id':7}, -802, None)))
        monkeypatch.setattr(daily, 'verified_bot', AsyncMock(return_value=sender))
        monkeypatch.setattr(daily, 'allowed', AsyncMock(return_value=True))
        monkeypatch.setattr(daily, 'enabled', AsyncMock(return_value=True))
        monkeypatch.setattr(ledger, 'backfill', AsyncMock())
        try:
            async def attempt(now):
                return await daily.send_due(pool, AsyncMock(return_value=True), clock=lambda: now)

            result = await asyncio.gather(attempt(END), attempt(END))
            assert sorted(result) == [False, True]
            assert not await attempt(END) and not await attempt(END + timedelta(hours=1))
            sender.send_message.assert_awaited_once()
            assert sender.send_message.await_args.args[0] == -802
            assert await pool.fetchval('SELECT destination_message_ids FROM daily_summary_runs WHERE report_date=$1', DAY) == [42]
            sender.send_message.side_effect = TimeoutError
            with pytest.raises(TimeoutError):
                await attempt(END + daily.DAY)
            assert not await attempt(END + daily.DAY)
            assert await pool.fetchval('SELECT status FROM daily_summary_runs WHERE report_date=$1', DAY + daily.DAY) == 'uncertain'
        finally:
            await pool.execute('DELETE FROM daily_summary_runs WHERE report_date IN ($1,$2)', DAY, DAY + daily.DAY)
            await pool.close()
    asyncio.run(run())


@pytest.mark.parametrize('text,hits', [
    ('TP1 ✅', [1]), ('TP 1 ✔️', [1]), ('TP1✅ TP2✅', [1, 2]),
    ('hit TP2', [2]), ('TP1 & TP2 hit', [1, 2]), ('TP1 done', [1]),
    ('TP1 smashed', [1]), ('all targets hit', [ledger.ALL_TARGETS]),
    ('all TP hit', [ledger.ALL_TARGETS]), ('TP1 হিট', [1]), ('TP ১ হিট', [1]),
    ('TP1✅ TP2 next', [1]), ('tp1 & tp2 hit! tp2 done', [1, 2]),
])
def test_explicit_target_results(text, hits):
    assert ledger.events_in(text) == (['tp'], hits, None)
    fact = ledger.facts(receipt(11, text))
    assert fact['kind'] == 'update' and fact['tp_hits'] == hits


@pytest.mark.parametrize('text', ['SL ❌', 'hit SL', 'stopped out', 'এসএল হিট', 'SL hit'])
def test_stop_results(text):
    assert ledger.events_in(text) == (['sl'], [], None)


@pytest.mark.parametrize('text', ['if TP1 hits', 'waiting for TP2', 'TP2 next', 'if TP1 ✅', 'TP1 done?',
                                  'SL not hit', 'TP1234 hit', 'All targets not hit', 'TP2: 2300 ✅'])
def test_no_hypothetical_or_target_list_outcome(text):
    assert ledger.events_in(text) == ([], [], None)
    assert ledger.facts(receipt(10, text))['kind'] == 'other'


@pytest.mark.parametrize('tail,levels', [('TP1 ✅', []), ('TP1 ✅ 2310\nTP2: 2320', ['2310', '2320']),
                                        ('TP1: 2310 ✅\nTP2: 2320', ['2310', '2320'])])
def test_ticks_in_new_signal_are_not_updates(tail, levels):
    post = 'Gold BUY 2300 SL 2290\n' + tail
    assert ledger.events_in(post) == ([], [], None)
    item = ledger.facts(receipt(10, post))
    assert item['kind'] == 'signal' and item['take_profits'] == levels


def test_one_line_each_all_targets_stop_price_and_running_pips():
    signal = dict(ledger.facts(receipt(1, 'Gold BUY 2300 SL 2290 TP1: 2310 TP2: 2320 TP3: 2330')), id=1)
    def update(index, text):
        return dict(ledger.facts(receipt(index, text)), signal_id=1)
    rows = [signal, update(2, 'TP1 ✅'), update(3, 'hit TP2'), update(4, 'SL ❌'), update(5, '+120 pips running')]
    text = daily.render(DAY, rows)[0]
    assert text.count('XAUUSD BUY') == 1
    assert 'TP1 ✓ TP2 ✓ TP3 – · SL হিট 2290 · +120 পিপস' in text
    assert 'TP হিট 1 · SL হিট 1 · খোলা 0' in text
    assert 'TP1 ✓ TP2 ✓ TP3 ✓' in daily.render(DAY, [signal, update(2, 'all TP hit')])[0]
    assert 'TP1 – TP2 ✓ TP3 –' in daily.render(DAY, [signal, update(2, 'TP2 done')])[0]
    assert 'TP1 – TP2 – TP3 – · খোলা' in daily.render(DAY, [signal])[0]
    older = [dict(r, linked_targets=signal['take_profits'], linked_stop=signal['stop_loss'],
                  linked_symbol=signal['symbol']) for r in rows[1:]]
    text = daily.render(DAY, older)[0]
    assert text.count('আগের সিগন্যাল') == 1 and 'TP1 ✓ TP2 ✓ TP3 – · SL হিট 2290' in text


def test_only_validated_ai_update_counts():
    data = dict(validation_status='VALIDATED', classification='TAKE PROFIT UPDATE', symbol='XAUUSD')
    row = receipt(2, 'TP1✅ TP2✅', origin='ai', signal_data=data)
    assert ledger.facts(row)['tp_hits'] == [1, 2]
    assert ledger.facts(dict(row, signal_data=dict(data, validation_status='PARTIAL')))['kind'] == 'other'


@PG
def test_numbered_entries_and_zone_survive_summary_query(monkeypatch):
    from signalflex.ai_standardized import machine_data

    async def run():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            trade = dict(kind='signal', direction='BUY', symbol='XAUUSD', entry_zone_low='4192.00',
                         entry_zone_high='4196.00', stop_loss='4185.00', take_profits=['4204.00', '4222.00'],
                         take_profit_numbers=[1, 3])
            data = machine_data(trade, [], {})
            await ledger.insert_fact(conn, receipt(301, 'Wait for a close', origin='ai', signal_data=data))
            await ledger.insert_fact(conn, receipt(302, 'TP3 hit', source_reply_id=301))
            await ledger.insert_fact(conn, receipt(303, 'Gold SELL LIMIT E1 4240 E2 4245 SL 4252 TP 4230 / 4218'))
            await ledger.insert_fact(conn, receipt(304, 'Gold BUY ZONE 4200-4210 SL 4195 Wait for confirmation'))
            await ledger.insert_fact(conn, receipt(305, 'Gold SELL ZONE 4500-4510'))
            summary = '\n'.join(await daily.preview(conn, DAY, -802, None))
            assert 'মোট 3 সিগন্যাল' in summary
            assert 'BUY 4192.00–4196.00 · TP1 – TP3 ✓' in summary
            assert 'SELL E1 4240 · E2 4245' in summary
            assert 'BUY 4200–4210' in summary and '4500' not in summary
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(run())
