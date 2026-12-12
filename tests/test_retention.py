import asyncio, os
import asyncpg
import pytest
from signalflex.migrate import migrate
from signalflex.retention import prune


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_prune_removes_only_expired_settled_history(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'],min_size=1,max_size=2)
        try:
            source=await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES(-1009090,'Retention') RETURNING id")
            async def message(mid,age_days,status=None):
                row=await pool.fetchval("""INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at)
                    VALUES($1,$2,now()-make_interval(days=>$3),now()-make_interval(days=>$3)) RETURNING id""",source,mid,age_days)
                if status:
                    await pool.execute("INSERT INTO deliveries(message_id,destination_peer_id,status) VALUES($1,-2,$2)",row,status)
                return row
            old=await message(1,120,'delivered')
            await pool.execute("INSERT INTO message_revisions(message_id,revision,text,entities_json,content_hash) VALUES($1,1,'x','[]','h')",old)
            old_failed=await message(2,95,'failed')
            uncertain=await message(3,200,'uncertain')
            pending=await message(4,200,'pending')
            recent=await message(5,10,'delivered')
            bare=await message(6,91)
            alert_old=await pool.fetchval("INSERT INTO alerts(kind,resolved_at) VALUES('failure',now()-interval '40 days') RETURNING id")
            await pool.execute("INSERT INTO alert_notifications(alert_id,channel) VALUES($1,'email')",alert_old)
            alert_open=await pool.fetchval("INSERT INTO alerts(kind,created_at) VALUES('failure',now()-interval '200 days') RETURNING id")
            alert_new=await pool.fetchval("INSERT INTO alerts(kind,resolved_at) VALUES('failure',now()-interval '5 days') RETURNING id")
            account=await pool.fetchval("INSERT INTO accounts(label,session_secret_ref) VALUES('retention','RET') RETURNING id")
            for days in (40,5):
                await pool.execute("""INSERT INTO recovery_events(account_id,source_id,phase,started_at,finished_at)
                    VALUES($1,$2,'completed',now()-make_interval(days=>$3),now()-make_interval(days=>$3))""",account,source,days)

            removed=await prune(pool,batch=2)

            left={r['id'] for r in await pool.fetch('SELECT id FROM messages WHERE source_id=$1',source)}
            assert left=={uncertain,pending,recent}
            assert removed['messages']==3 and old_failed not in left and bare not in left
            assert await pool.fetchval('SELECT count(*) FROM message_revisions WHERE message_id=$1',old)==0
            alerts={r['id'] for r in await pool.fetch('SELECT id FROM alerts')}
            assert alert_old not in alerts and {alert_open,alert_new}<=alerts
            assert await pool.fetchval('SELECT count(*) FROM recovery_events WHERE account_id=$1',account)==1
            assert (await prune(pool))=={'messages':0,'recovery_events':0,'alerts':0}
        finally:
            await pool.close()
    asyncio.run(scenario())
