import asyncio,os,uuid
from contextlib import asynccontextmanager
from datetime import datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncpg
import pytest
from telethon import types
from signalflex.store import PostgresCaptureStore
from signalflex import fresh_start

@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'),reason='Dedicated PostgreSQL required')
def test_fresh_cutoff_preserves_ledger_blocks_old_and_recovers_future(monkeypatch):
 async def run():
  from signalflex.migrate import migrate
  monkeypatch.setenv("DATABASE_URL",os.environ["TEST_DATABASE_URL"])
  await migrate()
  pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'])
  suffix=uuid.uuid4().hex;peer=-123456789
  accounts=[];sid=None
  try:
   sid=await pool.fetchval('INSERT INTO sources(telegram_peer_id,title) VALUES($1,$2) RETURNING id',peer,suffix)
   for label in (suffix+'a',suffix+'b'):
    aid=await pool.fetchval('INSERT INTO accounts(label,session_secret_ref) VALUES($1,$1) RETURNING id',label);accounts.append(aid)
    await pool.execute('INSERT INTO account_sources VALUES($1,$2)',aid,sid)
   store=PostgresCaptureStore(pool,-987654,77)
   now=datetime.now(timezone.utc)
   def msg(mid,date):return SimpleNamespace(id=mid,date=date,peer_id=types.PeerChat(-peer),message='signal',entities=[],media=None)
   assert await store.capture(suffix+'a',peer,msg(1,now-timedelta(hours=1)),advance=True)==1
   entity=types.Chat(id=-peer,title='source',photo=types.ChatPhotoEmpty(),participants_count=1,date=now,version=1)
   @asynccontextmanager
   async def client(*args):yield SimpleNamespace(get_entity=AsyncMock(return_value=entity),get_messages=AsyncMock(return_value=[SimpleNamespace(id=100)]))
   monkeypatch.setattr('signalflex.onboarding.account_client',client)
   proxy=SimpleNamespace(fetch=AsyncMock(return_value=[{'id':sid,'telegram_peer_id':peer,'account_id':accounts[0]}]),acquire=pool.acquire)
   request=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=proxy)),state=SimpleNamespace(principal={'email':'owner@example.test'}))
   result=await fresh_start.prepare(request)
   assert result['enabled'] is False
   assert await store.checkpoint(suffix+'a',peer)==100 and await store.checkpoint(suffix+'b',peer)==100
   assert await pool.fetchval('SELECT count(*) FROM messages WHERE source_id=$1',sid)==1
   assert await pool.fetchval('SELECT last_error FROM deliveries WHERE message_id IN(SELECT id FROM messages WHERE source_id=$1)',sid)==fresh_start.RETIRED
   async with pool.acquire() as conn:
    async with conn.transaction():await fresh_start.activate_cutoff(conn,'owner@example.test')
   cutoff=await pool.fetchval('SELECT start_after_at FROM sources WHERE id=$1',sid)
   assert await store.capture(suffix+'b',peer,msg(99,cutoff+timedelta(seconds=2)),advance=True)==0
   assert await store.capture(suffix+'b',peer,msg(101,cutoff-timedelta(seconds=1)),advance=True)==0
   assert await store.edit(suffix+'b',peer,msg(1,now)) is False
   assert await store.edit_candidates(suffix+'b',peer)==[]
   assert await store.capture(suffix+'a',peer,msg(102,cutoff+timedelta(seconds=1)),advance=True)==1
   # Subsequent reconnect/recovery is not rebased or replayed.
   async with pool.acquire() as conn:
    async with conn.transaction():await fresh_start.activate_cutoff(conn,'owner@example.test')
   assert await pool.fetchval('SELECT start_after_at FROM sources WHERE id=$1',sid)==cutoff
   assert await store.capture(suffix+'b',peer,msg(102,cutoff+timedelta(seconds=1)),advance=True)==0
   assert await store.capture(suffix+'b',peer,msg(103,cutoff+timedelta(seconds=2)),advance=True)==1
  finally:
   if sid:
    for sql in ['DELETE FROM message_revisions WHERE message_id IN(SELECT id FROM messages WHERE source_id=$1)','DELETE FROM deliveries WHERE message_id IN(SELECT id FROM messages WHERE source_id=$1)','DELETE FROM messages WHERE source_id=$1','DELETE FROM checkpoints WHERE source_id=$1','DELETE FROM account_sources WHERE source_id=$1','DELETE FROM sources WHERE id=$1']:await pool.execute(sql,sid)
   await pool.execute('DELETE FROM accounts WHERE id=ANY($1::bigint[])',accounts)
   await pool.close()
 asyncio.run(run())
