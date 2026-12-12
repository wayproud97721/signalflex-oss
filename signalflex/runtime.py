"""Single-owner runtime with periodically refreshed source configuration."""
import asyncio
import time
import json
from telethon.sessions import StringSession
from signalflex.media import CollectorClient as TelegramClient
from signalflex.collector import Collector
from signalflex.store import PostgresCaptureStore
from signalflex.outbox import PostgresDeliveryStore
from signalflex.delivery import run_worker
from signalflex.transport import TelegramTransport
from signalflex.notifications import run_notifications, run_heartbeat
from signalflex.retention import run_retention
from signalflex.chatter_cleanup import run_chatter_cleanup
from signalflex.daily_summary import run_daily_summary
from signalflex.secrets import configuration, decrypt
from signalflex.settings import operational_settings
from signalflex.delivery_bot import delivery_bot_configuration
from signalflex.edit_worker import run_edit_worker, recover_edits
from signalflex.edit_transport import EditTransport
from signalflex import recovery_history
from signalflex.runtime_ownership import RuntimeNotOwner, STANDBY_RETRY_SECONDS


class Runtime:
    def __init__(self, pool):
        self.pool = pool
        self.lifecycle_lock = asyncio.Lock()
        self.clients = {}
        self.tasks = {}
        self.status = 'disabled'
        self.lock = None
        self._on_termination = None
        # One asyncpg connection allows one operation at a time; the delivery
        # worker, edit worker and supervisor all verify ownership through it.
        self.lock_guard = asyncio.Lock()
        self.worker = None
        self.edit_worker = None
        self.supervisor = None
        self.notifications = None
        self.delivery_enabled = False
        self.last_scan = {}
        self.expected_accounts = set()
        self.closing = False
        self.destination = None
        self.destination_thread_id = None
        self.recovery_wake = {}
        self.delivery_wake = asyncio.Event()
        self.edit_wake = asyncio.Event()
        self.supervisor_wake = asyncio.Event()
        self.scan_state = {}
        self.heartbeat = None
        self.retention = None
        self.cleanup = None
        self.daily_summary = None
        self.bot_warm = None
        self.ai_sources = None
        self.ai_wake = None
        self.pending_incident = None
        self.incident_recovery_pending = True
        self.next_delay_check = 0
        self.policy = {'retry_limit':20,'recovery_interval_seconds':5,'backlog_threshold_seconds':60}

    async def incident(self, phase, error=None):
        """Bounded best effort; DB outages rely on the independent dead-man monitor.

        Keep a sanitized pending incident in memory until PostgreSQL returns.
        Resolve only after a supervisor cycle confirms all workers are alive.
        """
        if phase == 'failure':
            self.pending_incident = type(error).__name__ if error else 'WorkerStopped'
            self.incident_recovery_pending = True
        try:
            async with asyncio.timeout(2):
                if self.pending_incident:
                    await self.pool.execute("""INSERT INTO alerts(kind,details)
                        SELECT 'runtime_failure',jsonb_build_object('error_type',$1::text)
                        WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='runtime_failure' AND resolved_at IS NULL)
                        """,self.pending_incident)
                    self.pending_incident = None
                if phase == 'recovery' and self.incident_recovery_pending:
                    await self.pool.execute("UPDATE alerts SET resolved_at=now() WHERE kind='runtime_failure' AND resolved_at IS NULL")
                    self.incident_recovery_pending = False
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # Never recurse, log provider errors, or block runtime recovery.

    async def check_edit_backlog(self):
        lagging = await self.pool.fetchval("""SELECT EXISTS(SELECT 1 FROM edit_jobs j
            JOIN message_revisions r ON r.message_id=j.message_id AND r.revision=j.revision
            WHERE j.status='pending' AND r.created_at<now()-$1::double precision*interval '1 second')""",
            self.policy['backlog_threshold_seconds'])
        if lagging:
            await self.pool.execute("""INSERT INTO alerts(kind,details)
                SELECT 'edit_backlog',jsonb_build_object('threshold_seconds',$1::integer)
                WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='edit_backlog' AND resolved_at IS NULL)""",
                self.policy['backlog_threshold_seconds'])
        else:
            await self.pool.execute("UPDATE alerts SET resolved_at=now() WHERE kind='edit_backlog' AND resolved_at IS NULL")

    async def check_delivery_delay(self):
        """Alert when recent deliveries take too long from source post to destination."""
        threshold = self.policy.get('delay_threshold_seconds', 30)
        row = await self.pool.fetchrow("""SELECT count(*) AS n, percentile_cont(0.95) WITHIN GROUP
            (ORDER BY extract(epoch FROM d.delivered_at-m.posted_at)) AS p95
            FROM deliveries d JOIN messages m ON m.id=d.message_id
            WHERE d.status='delivered' AND d.delivered_at>now()-interval '10 minutes'""")
        if row['n'] >= 3 and row['p95'] is not None and row['p95'] > threshold:
            await self.pool.execute("""INSERT INTO alerts(kind,details)
                SELECT 'delivery_slow',jsonb_build_object('threshold_seconds',$1::integer,'p95_seconds',round($2::numeric,1))
                WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='delivery_slow' AND resolved_at IS NULL)""",
                threshold, row['p95'])
        elif row['n'] == 0 or (row['p95'] is not None and row['p95'] <= threshold):
            await self.pool.execute("UPDATE alerts SET resolved_at=now() WHERE kind='delivery_slow' AND resolved_at IS NULL")

    def request_recovery(self, label):
        if label not in self.tasks:
            return False
        self.recovery_wake.setdefault(label,asyncio.Event()).set()
        return True

    def health(self):
        now = time.monotonic()
        return {'status': self.status, 'policy':dict(self.policy), 'accounts': {
            label: {'connected': label in self.clients,
                    'last_scan_age_seconds': round(now-self.last_scan[label],1) if label in self.last_scan else None,
                    'sources': {str(peer): {'phase':state['phase'],
                        'last_completed_age_seconds':round(now-state['completed'],1) if state.get('completed') else None}
                        for peer,state in self.scan_state.get(label,{}).items()}}
            for label in sorted(self.expected_accounts)}}

    async def verify_ownership(self):
        lock = self.lock
        if lock is None:
            raise RuntimeNotOwner('Runtime lock connection is not held')
        async with self.lock_guard:
            if self.closing or self.lock is not lock:
                raise RuntimeNotOwner('Runtime is relinquishing ownership')
            await lock.fetchval('SELECT 1')

    async def can_claim(self):
        if not self.delivery_enabled or not self.clients or self.closing:
            return False
        # Verify ownership before each new external side effect. A terminated
        # connection cannot silently continue using another pooled connection.
        await self.verify_ownership()
        bot = await delivery_bot_configuration(self.pool)
        verified = await self.pool.fetchval("SELECT value FROM app_settings WHERE key='delivery_bot_destination_verified'")
        try:
            binding = json.loads(verified) if verified else {}
        except (ValueError, TypeError):
            return False
        expected={'bot_id':bot['id'],'peer_id':self.destination} if bot else {}
        if self.destination_thread_id is not None:expected['thread_id']=self.destination_thread_id
        return bool(bot and bot.get('token') and bot.get('id') and
                    binding == expected)

    async def start(self):
        candidate = await self.pool.acquire()
        try:
            acquired = await candidate.fetchval('SELECT pg_try_advisory_lock(78241022)')
        except BaseException:
            await self.pool.release(candidate)
            raise
        if not acquired:
            await self.pool.release(candidate)
            self.status = 'standby'
            return False
        self.lock = candidate
        store = PostgresDeliveryStore(self.pool,parallel=True, enabled=self.can_claim, destination=lambda:self.destination,
            retry_limit=lambda:self.policy['retry_limit'])
        await recovery_history.interrupt_unfinished(self.pool)
        await store.recover()
        await recover_edits(self.pool)
        await self.verify_ownership()

        def terminated(_connection):
            # A lost session releases the advisory lock without notice. Stop
            # local work immediately instead of waiting for the next scan.
            if self.lock is candidate and not self.closing:
                self.status = 'failed'
                self._cancel_group()

        self._on_termination = terminated
        candidate.add_termination_listener(terminated)
        self.worker = asyncio.create_task(run_worker(store, TelegramTransport(self.pool, self.clients), self.delivery_wake))
        self.edit_worker = asyncio.create_task(run_edit_worker(self.pool,EditTransport(self.pool,self.clients),self.can_claim,self.edit_wake))
        self.notifications = asyncio.create_task(run_notifications(self.pool))
        self.heartbeat = asyncio.create_task(run_heartbeat(self.pool,lambda:self.status in ('running','configuration_ready')))
        self.retention = asyncio.create_task(run_retention(self.pool))
        self.cleanup = asyncio.create_task(run_chatter_cleanup(self.pool, clients=self.clients, ownership_check=self.verify_ownership))
        self.daily_summary = asyncio.create_task(run_daily_summary(self.pool, self.can_claim))
        from signalflex.bot_delivery import keep_warm
        self.bot_warm = asyncio.create_task(keep_warm(self.pool,lambda:self.delivery_enabled and not self.closing))
        # Private AI analysis of opted-in restricted sources reuses the collector clients;
        # it has its own error handling and never stops the regular pipeline.
        from signalflex.ai_analysis import run_source_watcher
        self.ai_sources = asyncio.create_task(run_source_watcher(self.pool,self.clients,lambda:self.ai_wake and self.ai_wake()))
        self.supervisor = asyncio.create_task(self.supervise())
        self.status = 'starting'
        return True

    async def account(self, label, account_id, peers, api_id, api_hash, destination, session_version=None, destination_thread_id=None):
        while True:
            client = None
            try:
                encrypted = await self.pool.fetchval('SELECT encrypted_session FROM account_sessions WHERE account_id=$1',account_id)
                session = decrypt(encrypted) if encrypted else None
                if not session:
                    raise ValueError('Missing session secret')
                client = TelegramClient(StringSession(session), api_id, api_hash)
                async with asyncio.timeout(45):
                    await client.connect()
                    if not await client.is_user_authorized():
                        raise ValueError('Session authorization required')
                    # Populate access hashes for configured numeric peer IDs.
                    await client.get_dialogs()
                wake = self.recovery_wake.setdefault(label,asyncio.Event())
                pending_peers = set()
                def wake_peer(peer):
                    pending_peers.add(peer)
                    wake.set()
                collector = Collector(client, label, set(peers), PostgresCaptureStore(self.pool, destination,destination_thread_id,on_commit=self.delivery_wake.set,on_edit=self.edit_wake.set),wake=wake_peer)
                collector.register()
                # Event hints prioritize the changed peer; periodic full scans
                # still recover missed events, disconnects, and settling albums.
                self.clients[label] = client
                self.delivery_wake.set()
                self.edit_wake.set()
                next_full_scan = 0
                while True:
                    full_scan = time.monotonic() >= next_full_scan or not pending_peers
                    scan_peers = peers if full_scan else tuple(p for p in peers if p in pending_peers)
                    pending_peers.difference_update(scan_peers)
                    queue = list(scan_peers)
                    while queue:
                        # A peer with a new-message event jumps ahead of the
                        # rest of a periodic full scan instead of waiting for it.
                        hinted = next((p for p in peers if p in pending_peers), None)
                        if hinted is not None:
                            pending_peers.discard(hinted)
                            if hinted in queue:
                                queue.remove(hinted)
                            peer = hinted
                        else:
                            peer = queue.pop(0)
                        state = self.scan_state.setdefault(label,{}).setdefault(peer,{})
                        if time.monotonic() < state.get('retry_at',0):
                            continue
                        state['phase'] = 'scanning'
                        run_id = await recovery_history.begin(self.pool,account_id,peer)
                        try:
                            async with asyncio.timeout(45):
                                await collector.recover(peer)
                                # Start the settle timer here. Other peers and
                                # reconciliation must not postpone its start.
                                settle = collector.settle_retry.pop(peer, None)
                                if settle is not None:
                                    asyncio.get_running_loop().call_later(
                                        max(0.05, settle + 0.05), wake_peer, peer)
                                # Edit reconciliation is a safety net for missed
                                # edit events; keep it off the new-message path.
                                elif full_scan and not pending_peers and time.monotonic() >= state.get('next_edit_scan',0):
                                    await collector.reconcile_edits(peer,self.policy.get('edit_reconciliation_window_hours',24))
                                    state['next_edit_scan']=time.monotonic()+self.policy.get('edit_reconciliation_interval_seconds',30)
                        except asyncio.CancelledError:
                            state['phase'] = 'interrupted'
                            try:
                                async with asyncio.timeout(2):
                                    await recovery_history.finish(self.pool,run_id,'interrupted',RuntimeError(),recovered_count=getattr(collector,'last_recovered_count',None))
                            except Exception:
                                pass  # Startup also repairs interrupted processes if DB is unavailable.
                            raise
                        except Exception as exc:
                            await recovery_history.finish(self.pool,run_id,'failed',exc,recovered_count=getattr(collector,'last_recovered_count',None))
                            delay = max(30,int(getattr(exc,'seconds',0)))
                            state.update(phase='error',retry_at=time.monotonic()+delay)
                            await self.pool.execute("""INSERT INTO alerts(kind,details)
                                SELECT 'source_recovery_error',jsonb_build_object('account',$1::text,'peer',$2::bigint,'error_type',$3::text)
                                WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='source_recovery_error'
                                AND resolved_at IS NULL AND details->>'account'=$1 AND details->>'peer'=($2::bigint)::text)""",label,peer,type(exc).__name__)
                            continue
                        await recovery_history.finish(self.pool,run_id,'completed',recovered_count=getattr(collector,'last_recovered_count',None))
                        state.update(phase='idle',completed=time.monotonic(),retry_at=0)
                        await self.pool.execute("""UPDATE alerts SET resolved_at=now()
                            WHERE kind='source_recovery_error' AND resolved_at IS NULL
                            AND details->>'account'=$1 AND details->>'peer'=$2::text""",label,str(peer))
                    if full_scan:
                        initial = label not in self.last_scan
                        self.last_scan[label] = time.monotonic()
                        # Publish readiness promptly after the final collector
                        # completes its initial scan, never merely on connect.
                        if initial and self.expected_accounts.issubset(self.last_scan):
                            self.supervisor_wake.set()
                        next_full_scan = time.monotonic()+self.policy['recovery_interval_seconds']
                    await self.pool.execute("""UPDATE alerts SET resolved_at=now()
                        WHERE kind='collector_error' AND resolved_at IS NULL AND details->>'account'=$1""", label)
                    try:
                        async with asyncio.timeout(max(0,next_full_scan-time.monotonic())):
                            await wake.wait()
                    except TimeoutError:
                        pass
                    wake.clear()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.clients.pop(label, None)
                await self.pool.execute("""INSERT INTO alerts(kind,details)
                    SELECT 'collector_error',jsonb_build_object('account',$1::text,'error_type',$2::text)
                    WHERE NOT EXISTS (SELECT 1 FROM alerts WHERE kind='collector_error'
                        AND resolved_at IS NULL AND details->>'account'=$1)""", label, type(exc).__name__)
            finally:
                self.clients.pop(label, None)
                self.last_scan.pop(label, None)
                if client:
                    try:
                        async with asyncio.timeout(10):
                            await client.disconnect()
                    except (TimeoutError, ConnectionError):
                        pass
            await asyncio.sleep(30)

    async def reconcile_accounts(self):
        """Bring collector tasks in line with the stored configuration.

        Caller holds lifecycle_lock. Changed accounts are cancelled and restarted with
        their new source list; capture is idempotent per (source, message), so a
        handover between collectors cannot create duplicate deliveries.
        """
        api, destination, enabled = await configuration(self.pool)
        policy = (await operational_settings(self.pool))['policy']
        if policy != self.policy:
            self.policy = dict(policy)
            for wake in self.recovery_wake.values():
                wake.set()
        from signalflex.bot_delivery import configured_thread
        self.destination_thread_id=await configured_thread(self.pool)
        self.destination = destination
        self.delivery_enabled = bool(api and destination and enabled)
        rows = await self.pool.fetch('''SELECT a.id,a.label,sess.updated_at,
            COALESCE(array_agg(s.telegram_peer_id ORDER BY s.telegram_peer_id)
                FILTER(WHERE s.id IS NOT NULL),'{}') AS peers
            FROM accounts a JOIN team_users u ON u.id=a.owner_user_id AND u.active LEFT JOIN account_sources x ON x.account_id=a.id
            JOIN account_sessions sess ON sess.account_id=a.id
            LEFT JOIN sources s ON s.id=x.source_id AND s.enabled AND NOT s.copying_restricted WHERE a.enabled
            GROUP BY a.id,sess.updated_at''')
        desired = {r['label']: (r['id'], tuple(r['peers']),api['id'],api['hash'],destination,r['updated_at'],self.destination_thread_id) for r in rows} if self.delivery_enabled else {}
        self.expected_accounts = set(desired)
        for label, (config, task) in list(self.tasks.items()):
            if desired.get(label) != config or task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                del self.tasks[label]
                self.scan_state.pop(label,None)
                self.recovery_wake.pop(label,None)
        for label, config in desired.items():
            if label not in self.tasks:
                self.tasks[label] = (config, asyncio.create_task(self.account(label, *config)))
        return desired, enabled

    async def apply_configuration(self):
        """Apply a just-committed configuration change at once (caller holds lifecycle_lock).

        Lets configuration edits take effect live, without pausing forwarding first.
        Does nothing when this instance is not the active runtime.
        """
        if self.closing or self.supervisor is None or self.supervisor.done() or self.lock is None:
            return
        try:
            await self.verify_ownership()
            await self.reconcile_accounts()
        except Exception:
            # The change is already committed; the supervisor's next pass (within
            # seconds) reconciles and reports any runtime problem.
            pass

    async def supervise(self):
        while True:
            async with self.lifecycle_lock:
                self.supervisor_wake.clear()
                # A lost lock connection must stop all sending, not create split brain.
                await self.verify_ownership()
                desired, enabled = await self.reconcile_accounts()
                healthy = desired and any(config[1] for config in desired.values()) and set(self.clients) == set(desired) and all(
                    label in self.last_scan and time.monotonic()-self.last_scan[label] < max(60,2*self.policy['recovery_interval_seconds']) for label in desired)
                source_errors = any(state.get('phase')=='error' for states in self.scan_state.values() for state in states.values())
                self.status = ('degraded' if source_errors else 'running' if healthy else 'waiting_for_accounts') if enabled else 'configuration_ready'
                if self.worker.done():
                    if self.worker.cancelled():
                        raise RuntimeError('Delivery worker cancelled unexpectedly')
                    await self.worker
                    raise RuntimeError('Delivery worker stopped')
                if self.edit_worker and self.edit_worker.done():
                    if self.edit_worker.cancelled():
                        raise RuntimeError('Edit worker cancelled unexpectedly')
                    await self.edit_worker
                    raise RuntimeError('Edit worker stopped')
                if self.notifications.done():
                    if self.notifications.cancelled():
                        raise RuntimeError('Notification worker cancelled unexpectedly')
                    await self.notifications
                    raise RuntimeError('Notification worker stopped')
                if self.heartbeat.done():
                    if self.heartbeat.cancelled():
                        raise RuntimeError('Heartbeat worker cancelled unexpectedly')
                    await self.heartbeat
                    raise RuntimeError('Heartbeat worker stopped')
                await self.incident('recovery')
                if self.delivery_enabled:
                    await self.check_edit_backlog()
                    lagging = await self.pool.fetchval("""SELECT EXISTS(SELECT 1 FROM deliveries d
                        JOIN messages m ON m.id=d.message_id WHERE d.status='pending'
                        AND m.captured_at<now()-$1::double precision*interval '1 second')""",self.policy['backlog_threshold_seconds'])
                    if lagging:
                        await self.pool.execute("""INSERT INTO alerts(kind,details)
                            SELECT 'delivery_backlog',jsonb_build_object('threshold_seconds',$1::integer)
                            WHERE NOT EXISTS(SELECT 1 FROM alerts WHERE kind='delivery_backlog' AND resolved_at IS NULL)""",self.policy['backlog_threshold_seconds'])
                    else:
                        await self.pool.execute("UPDATE alerts SET resolved_at=now() WHERE kind='delivery_backlog' AND resolved_at IS NULL")
                    if time.monotonic() >= self.next_delay_check:
                        self.next_delay_check = time.monotonic()+60
                        await self.check_delivery_delay()
            try:
                async with asyncio.timeout(5):
                    await self.supervisor_wake.wait()
            except TimeoutError:
                pass

    async def drain_paused(self):
        """Caller holds lifecycle_lock after verifying persisted forwarding pause."""
        self.delivery_enabled = False
        tasks = [task for _, task in self.tasks.values()]
        if self.worker:
            tasks.append(self.worker)
        if self.edit_worker:
            tasks.append(self.edit_worker)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        self.tasks.clear()
        self.clients.clear()
        self.last_scan.clear()
        self.scan_state.clear()
        self.recovery_wake.clear()
        self.expected_accounts.clear()
        if self.worker and not self.closing:
            store = PostgresDeliveryStore(self.pool,parallel=True,enabled=self.can_claim,destination=lambda:self.destination,
                retry_limit=lambda:self.policy['retry_limit'])
            self.worker = asyncio.create_task(run_worker(store,TelegramTransport(self.pool,self.clients),self.delivery_wake))
        if self.edit_worker and not self.closing:
            self.edit_worker = asyncio.create_task(run_edit_worker(self.pool,EditTransport(self.pool,self.clients),self.can_claim,self.edit_wake))
        self.status = 'configuration_ready'

    async def watch(self):
        while not self.closing:
            if self.supervisor is None:
                await asyncio.sleep(STANDBY_RETRY_SECONDS if self.status == 'standby' else 2)
                if self.closing:
                    return
                try:
                    await self.start()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.status = 'failed'
                    await self.incident('failure',exc)
                    await self.stop_group()
                continue
            try:
                await self.supervisor
            except asyncio.CancelledError:
                # A child task cancellation must not silently stop recovery.
                # Only cancellation of this watcher (application shutdown) is
                # propagated; an independently cancelled supervisor is failed.
                if asyncio.current_task().cancelling() or self.closing:
                    raise
                await self.incident('failure', RuntimeError('Supervisor cancelled unexpectedly'))
            except Exception as exc:
                await self.incident('failure',exc)
            else:
                await self.incident('failure')
            self.status = 'failed'
            await self.stop_group()

    def _cancel_group(self):
        self.delivery_enabled = False
        tasks = [t for t in [self.worker,self.edit_worker,self.notifications,self.heartbeat,self.retention,self.cleanup,self.daily_summary,self.bot_warm,self.ai_sources,self.supervisor] if t]
        tasks += [task for _,task in self.tasks.values()]
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        return tasks

    async def stop_group(self):
        await asyncio.gather(*self._cancel_group(), return_exceptions=True)
        self.worker = self.edit_worker = self.notifications = self.heartbeat = self.retention = self.cleanup = self.daily_summary = self.bot_warm = self.ai_sources = self.supervisor = None
        self.tasks.clear()
        self.clients.clear()
        self.last_scan.clear()
        self.scan_state.clear()
        self.recovery_wake.clear()
        if self.lock:
            lock,self.lock = self.lock,None
            try:
                async with self.lock_guard:
                    if self._on_termination is not None:
                        lock.remove_termination_listener(self._on_termination)
                    await lock.execute('SELECT pg_advisory_unlock(78241022)')
            except Exception:
                pass  # A dead connection has already released session locks.
            finally:
                self._on_termination = None
                await self.pool.release(lock)

    async def close(self):
        self.closing = True
        watcher = getattr(self,'watcher',None)
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher,return_exceptions=True)
        await self.stop_group()
        self.status = 'stopped'
