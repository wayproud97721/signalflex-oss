import asyncio, os
import asyncpg
import pytest
from signalflex.migrate import migrate
from signalflex.chatter_cleanup import cleanup_once


class Bot:
    def __init__(self):
        self.calls = []

    async def request(self, method, payload):
        self.calls.append((method, payload))
        return True


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_only_old_bot_sent_chatter_is_deleted_from_telegram(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool = await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'], min_size=1, max_size=2)
        try:
            source = await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-1007070,'Chatter') RETURNING id")
            async def post(mid, text, minutes, media=None, sender='bot'):
                message = await pool.fetchval("""INSERT INTO messages(source_id,telegram_message_id,posted_at,text,media_reference)
                    VALUES($1,$2,now(),$3,$4) RETURNING id""", source, mid, text, media)
                return await pool.fetchval("""INSERT INTO deliveries(message_id,destination_peer_id,status,delivered_at,
                    destination_message_ids,sender_type) VALUES($1,-100555,'delivered',now()-make_interval(mins=>$2),ARRAY[$3::bigint],$4)
                    RETURNING id""", message, minutes, 900 + mid, sender)
            hello = await post(1, 'Good morning everyone', 90)
            sticker = await post(2, '', 90, '{"kind":"document","id":"5"}')
            signal = await post(3, 'XAUUSD BUY 2650 SL 2640', 90)
            chart = await post(4, '', 90, '{"kind":"photo","id":"6"}')
            fresh = await post(5, 'Good night', 5)
            legacy = await post(6, 'hello', 90, sender='account')
            bot = Bot()
            async def factory():
                return bot
            assert await cleanup_once(pool, factory) == 2
            assert sorted(p['message_ids'][0] for _, p in bot.calls) == [901, 902]
            assert all(m == 'deleteMessages' and p['chat_id'] == -100555 for m, p in bot.calls)
            status = {r['id']: r['cleanup_status'] for r in await pool.fetch(
                'SELECT id,cleanup_status FROM deliveries WHERE message_id IN (SELECT id FROM messages WHERE source_id=$1)', source)}
            assert status == {hello: 'deleted', sticker: 'deleted', signal: 'kept', chart: 'kept', fresh: None, legacy: 'kept'}
            # History stays in the database.
            assert await pool.fetchval('SELECT count(*) FROM messages WHERE source_id=$1', source) == 6
            assert await cleanup_once(pool, factory) == 0
        finally:
            await pool.close()
    asyncio.run(scenario())
