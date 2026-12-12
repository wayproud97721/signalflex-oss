"""Explicit paused cutover; retained ledgers never become automatic replay."""
import asyncio
from fastapi import HTTPException
from telethon import types,utils
from signalflex.secrets import set_setting

RETIRED = 'Fresh start; automatic replay prohibited'

async def retire(conn):
    await conn.execute("""UPDATE deliveries SET status='failed',last_error=$1
        WHERE status IN ('pending','failed','incomplete') AND delivered_at IS NULL
        AND destination_message_id IS NULL AND COALESCE(cardinality(destination_message_ids),0)=0""",RETIRED)
    await conn.execute("""UPDATE edit_jobs SET status='failed',last_error=$1
        WHERE status IN ('pending','failed','incomplete')
        AND COALESCE(cardinality(destination_message_ids),0)=0""",RETIRED)

async def prepare(request):
    from signalflex.onboarding import account_client
    pool=request.app.state.pool
    rows=await pool.fetch("""SELECT DISTINCT ON(s.id) s.id,s.telegram_peer_id,a.id AS account_id
        FROM sources s JOIN account_sources x ON x.source_id=s.id JOIN accounts a ON a.id=x.account_id
        JOIN team_users u ON u.id=a.owner_user_id AND u.active
        JOIN account_sessions se ON se.account_id=a.id
        WHERE s.enabled AND a.enabled AND s.archived_at IS NULL AND a.archived_at IS NULL
        ORDER BY s.id,a.id""")
    if not rows:raise HTTPException(409,'Enable an authorized account and source before preparing a fresh start')
    tips=[]
    async with asyncio.timeout(60):
        for row in rows:
            async with account_client(pool,row['account_id']) as client:
                entity=await client.get_entity(row['telegram_peer_id'])
                if not isinstance(entity,(types.Chat,types.Channel)) or utils.get_peer_id(entity)!=row['telegram_peer_id']:
                    raise HTTPException(409,'Source identity could not be verified')
                if getattr(entity,'noforwards',False):raise HTTPException(409,'Source restricts copying')
                latest=await client.get_messages(entity,limit=1)
                tip=latest[0].id if latest else 0
                tips.append((row['id'],tip))
    async with pool.acquire() as conn:
        async with conn.transaction():
            for source,tip in tips:
                await conn.execute("""UPDATE sources SET start_after_message_id=GREATEST(COALESCE(start_after_message_id,0),$2),
                    start_after_at=clock_timestamp() WHERE id=$1""",source,tip)
                await conn.execute("""INSERT INTO checkpoints(account_id,source_id,last_message_id)
                    SELECT account_id,source_id,$2 FROM account_sources WHERE source_id=$1
                    ON CONFLICT(account_id,source_id) DO UPDATE SET last_message_id=GREATEST(checkpoints.last_message_id,EXCLUDED.last_message_id),updated_at=now()""",source,tip)
            await retire(conn)
            await set_setting(conn,'fresh_start_pending','true')
            await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',request.state.principal['email'],f'fresh_start_prepared:{len(tips)}')
    return {'prepared':True,'enabled':False,'source_count':len(tips),'cutoff_pending_activation':True}

async def activate_cutoff(conn,actor):
    if await conn.fetchval("SELECT value FROM app_settings WHERE key='fresh_start_pending'")!='true':return
    cutoff=await conn.fetchval("SELECT date_trunc('second',clock_timestamp())+interval '1 second'")
    # Every selected source gets the activation boundary, even if mapped after preparation.
    await conn.execute("""UPDATE sources SET start_after_at=$1,
        start_after_message_id=COALESCE(start_after_message_id,0) WHERE enabled AND archived_at IS NULL""",cutoff)
    await retire(conn)
    await set_setting(conn,'fresh_start_pending','false')
    await conn.execute('INSERT INTO audit_events(actor,action) VALUES($1,$2)',actor,'fresh_start_activated')
