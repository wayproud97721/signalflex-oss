"""Only mock bots and rollback-only database fixtures are used."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest
from telethon import types

from signalflex import chatter_cleanup as cleanup
from signalflex.migrate import migrate


@pytest.mark.parametrize('text', [
    'Gold TP1 hit', 'XAUUSD', 'NFP today', 'Rate decision', 'CPI', 'Wait for confirmation',
    'এন্ট্রি জোন', 'সুদের হার বেড়েছে', 'মূল্যস্ফীতি', 'গোল্ড সেল', 'নতুন খবর', '২৪৫০', '৩.১৪',
])
def test_protect_trading_and_market_news(text):
    assert cleanup.is_signal_related(text)


@pytest.mark.parametrize('text', ['সুপ্রভাত', 'Good morning', 'Join our VIP group', '🙂'])
def test_general_chatter(text):
    assert not cleanup.is_signal_related(text)


def sent(mid, *, sender=77, pinned=False, age=7, content='hello', photo=None):
    return SimpleNamespace(id=mid, sender_id=sender, pinned=pinned, peer_id=types.PeerChat(555),
        date=datetime.now(timezone.utc)-timedelta(hours=age), edit_date=None, message=content,
        media=photo, photo=photo, document=None)


def test_pin_or_authorship_uncertainty_fails_closed():
    async def case():
        for item in [sent(1, sender=88), sent(1, pinned=True), sent(1, pinned=None), sent(1, age=48),
                     sent(2), sent(1, age=1), None]:
            client = SimpleNamespace(get_messages=AsyncMock(return_value=[item]))
            assert await cleanup.inspect_receipts({'sample': client}, -555, [1], 77, 360) is None
    asyncio.run(case())


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_main_only_dry_run_and_receipt_fences(monkeypatch):
    async def case():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            source = await conn.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-1007070,'Sample') RETURNING id")
            await conn.execute("DELETE FROM app_settings WHERE key IN ('cleanup_policy','external_effects_suspended')")
            monkeypatch.setattr(cleanup, 'cleanup_minutes', AsyncMock(return_value=360))
            monkeypatch.setattr(cleanup, 'destination', AsyncMock(return_value=({'id': 77}, -555, None)))
            async def post(mid, text='hello', age=7, peer=-555, sender=77, receipts=True):
                message = await conn.fetchval("""INSERT INTO messages(source_id,telegram_message_id,posted_at,text)
                    VALUES($1,$2,now(),$3) RETURNING id""", source, mid, text)
                return await conn.fetchval("""INSERT INTO deliveries(message_id,destination_peer_id,status,delivered_at,
                    synced_revision,destination_message_ids,sender_type,sender_id) VALUES($1,$2,'delivered',now()-make_interval(hours=>$3),
                    1,$4::bigint[],'bot',$5) RETURNING id""", message, peer, age, [mid] if receipts else [], sender)
            await post(1)
            await post(2, 'Gold TP hit')
            await post(3, 'সুদের হার')
            await post(4, age=3)
            await post(5, peer=-777)
            await post(6, sender=88)
            await post(7, age=47)
            await post(8, receipts=False)
            for i in range(9, 16):
                await post(i)
            await conn.execute("""INSERT INTO daily_summary_runs(report_date,destination_peer_id,status,destination_message_ids,part_count)
                VALUES('2001-01-01',-555,'delivered',ARRAY[12],1)""")
            for mid,kind in [(21,'other'), (22,'news'), (23,'signal')]:
                await conn.execute("""INSERT INTO ai_jobs(origin,authorized_confirmed,source_label,input_text,input_sha256,status,
                    extraction,destination_peer_id,destination_message_ids,delivered_at)
                    VALUES('restricted_source',true,'sample','hello',$1,'delivered',$2::jsonb,-555,ARRAY[$3::bigint],now()-interval '7 hours')""",
                    'sample-cleanup-'+str(mid), json.dumps({'kind': kind}), mid)
            items = {1: sent(1), 9: sent(9, sender=88), 10: sent(10, pinned=True),
                     11: sent(11, photo=SimpleNamespace(id=11)), 13: sent(13, photo=SimpleNamespace(id=13)),
                     14: sent(14, content='BUY', photo=SimpleNamespace(id=14)),
                     15: sent(15), 21: sent(21, content='General\n📡 Sample · 2 Jun, 4:55 PM')}
            items[15].media = items[15].document = SimpleNamespace(
                attributes=[types.DocumentAttributeSticker(alt='emoji', stickerset=types.InputStickerSetEmpty())],
                mime_type='image/webp')
            async def read(peer, ids):
                assert peer == -555
                return [items[i] for i in ids]
            clients = {'sample': SimpleNamespace(get_messages=read)}
            bot = SimpleNamespace(request=AsyncMock(return_value=True), expected_id=77)
            factory = AsyncMock(return_value=bot)
            async def vision(pool, client, item):
                if item.id == 13:
                    raise TimeoutError()
                return 'other'
            classify = AsyncMock(side_effect=vision)
            monkeypatch.setattr(cleanup, 'vision', classify)
            assert await cleanup.cleanup_once(conn, factory, clients=clients) == 0
            preview = json.loads(await conn.fetchval("SELECT value FROM app_settings WHERE key='group_cleanup_status'"))
            assert preview['dry_run'] and preview['vision_pending'] == 2
            assert sorted(r['id'] for r in preview['candidates']) == [1,15,21]
            assert all(set(r) == {'id','kind','reason'} for r in preview['candidates'])
            assert 'hello' not in json.dumps(preview)
            assert not await conn.fetchval("""SELECT count(*) FROM deliveries d JOIN messages m ON m.id=d.message_id
                WHERE m.source_id=$1 AND cleanup_status IS NOT NULL""", source)
            factory.assert_not_called()
            classify.assert_not_called()
            await conn.execute("""INSERT INTO app_settings(key,value) VALUES
                ('cleanup_policy','{"group_dry_run":false}'),('group_cleanup_binding','[77,-555,null]')
                ON CONFLICT(key) DO UPDATE SET value=excluded.value""")
            # A stale restored active flag cannot activate production cleanup.
            assert await cleanup.cleanup_once(conn, factory, clients=clients) == 0
            factory.assert_not_called()
            # Exercise the implementation only against synthetic receipts.
            monkeypatch.setattr(cleanup.retention, 'policy', AsyncMock(return_value=
                cleanup.retention.CleanupPolicy(group_dry_run=False)))
            old = await post(16)
            await conn.execute("UPDATE deliveries SET cleanup_vision='other' WHERE id=$1",old)
            items[16] = sent(16,photo=SimpleNamespace(id=1234))
            await post(17)
            items[17] = sent(17)
            await conn.execute("UPDATE messages SET revision=2 WHERE source_id=$1 AND telegram_message_id=17",source)
            assert await cleanup.cleanup_once(conn, factory, clients=clients) == 4
            calls = [c.args for c in bot.request.await_args_list]
            assert all(name=='deleteMessages' and body['chat_id']==-555 for name,body in calls)
            assert sorted(body['message_ids'][0] for _,body in calls)==[1,11,15,21]
            assert await cleanup.cleanup_once(conn, factory, clients=clients) == 0
            assert classify.await_count == 2
            assert await conn.fetchval('SELECT count(*) FROM messages WHERE source_id=$1', source) == 17
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(case())
