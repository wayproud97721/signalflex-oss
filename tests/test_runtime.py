import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from signalflex.runtime import Runtime
from signalflex.outbox import PostgresDeliveryStore
from signalflex.delivery import run_worker


def test_disabled_claim_does_not_touch_database():
    async def scenario():
        pool=SimpleNamespace(fetchrow=AsyncMock())
        store=PostgresDeliveryStore(pool,enabled=AsyncMock(return_value=False))
        assert await store.claim() is None
        pool.fetchrow.assert_not_awaited()
    asyncio.run(scenario())


def test_claim_requires_live_runtime_lock():
    async def scenario():
        runtime=Runtime(None)
        runtime.delivery_enabled=True
        runtime.clients['a']=object()
        runtime.lock=SimpleNamespace(fetchval=AsyncMock(side_effect=ConnectionError('lost')))
        pool=SimpleNamespace(fetchrow=AsyncMock())
        store=PostgresDeliveryStore(pool,enabled=runtime.can_claim)
        with pytest.raises(ConnectionError):
            await store.claim()
        pool.fetchrow.assert_not_awaited()
    asyncio.run(scenario())


def test_health_reports_scan_freshness_not_just_connection():
    runtime=Runtime(None)
    runtime.expected_accounts={'a','b'}
    runtime.clients={'a':object()}
    runtime.last_scan={'a':time.monotonic()-75}
    health=runtime.health()
    assert health['accounts']['a']['last_scan_age_seconds']>=75
    assert health['accounts']['b']=={'connected':False,'last_scan_age_seconds':None,'sources':{}}


def test_manual_recovery_only_wakes_existing_account():
    runtime=Runtime(None)
    assert not runtime.request_recovery('missing')
    runtime.tasks['a']=(None,None)
    assert runtime.request_recovery('a')
    assert runtime.recovery_wake['a'].is_set()


def test_cancel_inflight_send_quarantines_once():
    async def scenario():
        entered=asyncio.Event()
        async def send(job):
            entered.set()
            await asyncio.Event().wait()
        store=SimpleNamespace(claim=AsyncMock(return_value={'id':1}),uncertain=AsyncMock())
        task=asyncio.create_task(run_worker(store,SimpleNamespace(send=send)))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        store.uncertain.assert_awaited_once_with({'id':1})
    asyncio.run(scenario())


def test_stop_group_cancels_workers_before_releasing_ownership():
    async def scenario():
        events=[]
        async def worker():
            try:
                await asyncio.Event().wait()
            finally:
                events.append('worker_stopped')
        async def release(lock):
            events.append('lock_released')
        runtime=Runtime(SimpleNamespace(release=release))
        runtime.lock=SimpleNamespace(execute=AsyncMock())
        runtime.worker=asyncio.create_task(worker())
        await asyncio.sleep(0)
        await runtime.stop_group()
        assert events==['worker_stopped','lock_released']
        assert runtime.lock is None and not runtime.delivery_enabled
    asyncio.run(scenario())


def test_retry_limit_is_terminal_without_schedule():
    async def scenario():
        pool=SimpleNamespace(execute=AsyncMock())
        store=PostgresDeliveryStore(pool)
        store.failed=AsyncMock()
        await store.retry({'id':1,'attempt_count':20},10)
        store.failed.assert_awaited_once()
        pool.execute.assert_not_awaited()
    asyncio.run(scenario())


def test_retry_policy_changes_apply_to_existing_store():
    async def scenario():
        pool=SimpleNamespace(execute=AsyncMock())
        policy={'retry_limit':5}
        store=PostgresDeliveryStore(pool,retry_limit=lambda:policy['retry_limit'])
        store.failed=AsyncMock()
        await store.retry({'id':1,'attempt_count':3},10)
        pool.execute.assert_awaited_once()
        policy['retry_limit']=2
        await store.retry({'id':1,'attempt_count':3},10)
        store.failed.assert_awaited_once()
        assert pool.execute.await_count==1
    asyncio.run(scenario())


def test_pause_drains_active_collector_and_send_before_return():
    async def scenario():
        runtime=Runtime(SimpleNamespace())
        runtime.closing=True  # Do not start a replacement worker in this isolated test.
        stopped=[]
        async def job(name):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(name)
        runtime.worker=asyncio.create_task(job('delivery'))
        runtime.tasks['a']=(None,asyncio.create_task(job('collector')))
        runtime.clients['a']=object()
        runtime.delivery_enabled=True
        await asyncio.sleep(0)
        async with runtime.lifecycle_lock:
            await runtime.drain_paused()
        assert sorted(stopped)==['collector','delivery']
        assert not runtime.tasks and not runtime.clients and not runtime.delivery_enabled
        assert runtime.status=='configuration_ready'
    asyncio.run(scenario())


def test_restart_reuses_encrypted_authorized_session_without_login_code(monkeypatch):
    from cryptography.fernet import Fernet
    from signalflex.secrets import encrypt
    import signalflex.runtime as module
    async def scenario():
        monkeypatch.setenv('SESSION_ENCRYPTION_KEY',Fernet.generate_key().decode())
        encrypted=encrypt('saved-authorized-session')
        sessions=[]
        monkeypatch.setattr(module,'StringSession',lambda value:sessions.append(value) or value)
        clients=[]
        def factory(*args):
            client=SimpleNamespace(connect=AsyncMock(),is_user_authorized=AsyncMock(return_value=True),
                get_dialogs=AsyncMock(),add_event_handler=lambda *a:None,disconnect=AsyncMock(),
                send_code_request=AsyncMock(),sign_in=AsyncMock())
            clients.append(client)
            return client
        monkeypatch.setattr(module,'TelegramClient',factory)
        pool=SimpleNamespace(fetchval=AsyncMock(return_value=encrypted),execute=AsyncMock())
        for _ in range(2):
            runtime=Runtime(pool)
            task=asyncio.create_task(runtime.account('saved',1,(),123,'hash',-3))
            try:
                async with asyncio.timeout(1):
                    while 'saved' not in runtime.clients:
                        await asyncio.sleep(0)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError): await task
        assert sessions==['saved-authorized-session','saved-authorized-session']
        for client in clients:
            client.is_user_authorized.assert_awaited_once()
            client.send_code_request.assert_not_awaited()
            client.sign_in.assert_not_awaited()
            client.disconnect.assert_awaited_once()
    asyncio.run(scenario())


@pytest.mark.parametrize('bot,binding,allowed',[
    (None,'{"bot_id":42,"peer_id":-2}',False),
    ({'token':'token','id':42},None,False),
    ({'token':'token','id':42},'not-json',False),
    ({'token':'token','id':42},'{"bot_id":99,"peer_id":-2}',False),
    ({'token':'token','id':42},'{"bot_id":42,"peer_id":-3}',False),
    ({'token':'','id':42},'{"bot_id":42,"peer_id":-2}',False),
    ({'token':'token','id':42},'{"bot_id":42,"peer_id":-2}',True),
])
def test_claim_requires_verified_exact_delivery_bot_destination(monkeypatch,bot,binding,allowed):
    import signalflex.runtime as module
    async def scenario():
        pool=SimpleNamespace(fetchval=AsyncMock(return_value=binding))
        runtime=Runtime(pool)
        runtime.delivery_enabled=True
        runtime.clients['collector']=object()
        runtime.destination=-2
        runtime.lock=SimpleNamespace(fetchval=AsyncMock(return_value=1))
        monkeypatch.setattr(module,'delivery_bot_configuration',AsyncMock(return_value=bot))
        assert await runtime.can_claim() is allowed
        runtime.lock.fetchval.assert_awaited_once_with('SELECT 1')
    asyncio.run(scenario())

def test_supervisor_rejects_normally_exited_delivery_worker(monkeypatch):
    import signalflex.runtime as module
    async def scenario():
        runtime=Runtime(SimpleNamespace(fetch=AsyncMock(return_value=[]),fetchval=AsyncMock(return_value=None)))
        runtime.lock=SimpleNamespace(fetchval=AsyncMock(return_value=1))
        monkeypatch.setattr(module,'configuration',AsyncMock(return_value=(None,None,False)))
        monkeypatch.setattr(module,'operational_settings',AsyncMock(return_value={'policy':runtime.policy}))
        runtime.worker=asyncio.create_task(asyncio.sleep(0))
        await runtime.worker
        with pytest.raises(RuntimeError,match='Delivery worker stopped'):
            await asyncio.wait_for(runtime.supervise(),1)
    asyncio.run(scenario())


def test_runtime_incident_redacted_dedup_and_healthy_resolution():
    async def scenario():
        pool=SimpleNamespace(execute=AsyncMock())
        runtime=Runtime(pool)
        await runtime.incident('failure',ValueError('secret-token-must-not-persist'))
        sql,args=pool.execute.call_args_list[0].args
        assert args=='ValueError' and 'secret-token' not in str(pool.execute.call_args)
        assert 'NOT EXISTS' in sql
        assert runtime.incident_recovery_pending
        await runtime.incident('recovery')
        assert 'resolved_at=now()' in pool.execute.call_args.args[0]
        count=pool.execute.await_count
        await runtime.incident('recovery')
        assert pool.execute.await_count==count
    asyncio.run(scenario())


def test_runtime_db_outage_retains_incident_until_recovery():
    async def scenario():
        pool=SimpleNamespace(execute=AsyncMock(side_effect=OSError('secret-dsn')))
        runtime=Runtime(pool)
        await runtime.incident('failure',ConnectionError('secret'))
        assert runtime.pending_incident=='ConnectionError'
        pool.execute.side_effect=None
        await runtime.incident('recovery')
        assert runtime.pending_incident is None
        assert not runtime.incident_recovery_pending
        assert pool.execute.await_count==3
    asyncio.run(scenario())


def test_edit_backlog_checks_revision_age_and_deduplicates_then_resolves():
    async def scenario():
        pool=SimpleNamespace(fetchval=AsyncMock(side_effect=[True,True,False]),execute=AsyncMock())
        runtime=Runtime(pool)
        for _ in range(3):await runtime.check_edit_backlog()
        sql,threshold=pool.fetchval.call_args.args
        assert "j.status='pending'" in sql and 'r.created_at<' in sql and threshold==60
        assert 'NOT EXISTS' in pool.execute.call_args_list[0].args[0]
        assert 'NOT EXISTS' in pool.execute.call_args_list[1].args[0]
        assert 'resolved_at=now()' in pool.execute.call_args_list[2].args[0]
    asyncio.run(scenario())


@pytest.fixture(autouse=True)
def isolate_recovery_history_in_runtime_unit_tests(monkeypatch):
    from signalflex import recovery_history
    monkeypatch.setattr(recovery_history,'begin',AsyncMock(return_value=1))
    monkeypatch.setattr(recovery_history,'finish',AsyncMock())
    monkeypatch.setattr(recovery_history,'interrupt_unfinished',AsyncMock())


@pytest.mark.parametrize('name', ['worker', 'edit_worker', 'notifications', 'heartbeat'])
def test_supervisor_treats_cancelled_child_as_recoverable_failure(name):
    async def scenario():
        runtime = Runtime(None)
        runtime.verify_ownership = AsyncMock()
        runtime.reconcile_accounts = AsyncMock(return_value=({}, False))
        tasks = []
        for attr in ('worker', 'edit_worker', 'notifications', 'heartbeat'):
            task = asyncio.create_task(asyncio.Event().wait())
            setattr(runtime, attr, task)
            tasks.append(task)
        getattr(runtime, name).cancel()
        await asyncio.gather(getattr(runtime, name), return_exceptions=True)
        try:
            with pytest.raises(RuntimeError, match='cancelled unexpectedly'):
                await runtime.supervise()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    asyncio.run(scenario())


def test_cancelled_supervisor_does_not_cancel_runtime_recovery():
    async def scenario():
        runtime = Runtime(None)
        runtime.supervisor = asyncio.create_task(asyncio.Event().wait())
        runtime.supervisor.cancel()
        await asyncio.gather(runtime.supervisor, return_exceptions=True)
        runtime.incident = AsyncMock()
        async def stop():
            runtime.closing = True
        runtime.stop_group = AsyncMock(side_effect=stop)
        await runtime.watch()
        runtime.stop_group.assert_awaited_once()
        assert runtime.incident.call_args.args[0] == 'failure'
        assert runtime.status == 'failed'
    asyncio.run(scenario())


def test_explicit_watcher_shutdown_still_propagates_cancellation():
    async def scenario():
        runtime = Runtime(None)
        runtime.supervisor = asyncio.create_task(asyncio.Event().wait())
        runtime.stop_group = AsyncMock()
        watcher = asyncio.create_task(runtime.watch())
        await asyncio.sleep(0)
        watcher.cancel()
        with pytest.raises(asyncio.CancelledError):
            await watcher
        runtime.stop_group.assert_not_awaited()
        assert runtime.supervisor.cancelled()
    asyncio.run(scenario())


@pytest.mark.parametrize("row", [None, {"id": 7}])
def test_cancel_after_claim_commit_before_row_return(row):
    async def scenario():
        committed = asyncio.Event()
        respond = asyncio.Event()

        async def fetchrow(*args, **kwargs):
            committed.set()
            await respond.wait()
            return row

        store = PostgresDeliveryStore(SimpleNamespace(fetchrow=fetchrow))
        store.release_unstarted = AsyncMock()
        transport = SimpleNamespace(send=AsyncMock())
        worker = asyncio.create_task(run_worker(store, transport))
        async with asyncio.timeout(2):
            await committed.wait()
            worker.cancel()
            await asyncio.sleep(0)
            worker.cancel()
            respond.set()
            with pytest.raises(asyncio.CancelledError):
                await worker
        if row is None:
            store.release_unstarted.assert_not_awaited()
        else:
            store.release_unstarted.assert_awaited_once_with(row)
        transport.send.assert_not_awaited()
    asyncio.run(scenario())
