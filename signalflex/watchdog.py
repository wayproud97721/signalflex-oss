"""Database outage alerts that do not depend on the database.

Alerts normally live in PostgreSQL, so a database outage cannot raise one. This
watchdog keeps the last known alert channels in memory, probes the database,
and notifies the owner directly when it stays unreachable. When it returns, a
recovery notice is sent and the outage is recorded as an already resolved
alert for the dashboard history. A whole-VPS outage is covered by the external
heartbeat monitor instead.
"""
import asyncio
import os
import time
import httpx
from signalflex.notifications import enabled_channels, send_email, send_telegram
from signalflex.settings import operational_settings

ORIGIN = os.environ.get('PUBLIC_ORIGIN', 'http://localhost:8000')


class DatabaseWatchdog:
    def __init__(self, pool, is_owner, interval=10, fail_after=3, clock=time.monotonic, http=None):
        self.pool = pool
        self.is_owner = is_owner      # only the instance that held the runtime lock notifies
        self.interval = interval
        self.fail_after = fail_after
        self.clock = clock
        self.http = http
        self.config = None
        self.was_owner = False
        self.failures = 0
        self.down_since = None
        self.notified = False

    async def probe(self):
        async with asyncio.timeout(3):
            await self.pool.fetchval('SELECT 1')

    async def notify(self, text, subject):
        if not self.config:
            return
        channels = enabled_channels(self.config)
        client = self.http or httpx.AsyncClient(timeout=15)
        try:
            for channel in channels:
                try:
                    if channel == 'telegram':
                        await send_telegram(client, self.config['telegram'], text)
                    else:
                        await asyncio.to_thread(send_email, text, self.config['email'], subject)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass  # Best effort; errors may contain credentials.
        finally:
            if self.http is None:
                await client.aclose()

    async def step(self):
        try:
            await self.probe()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.failures += 1
            if self.down_since is None:
                self.down_since = self.clock()
            if self.failures >= self.fail_after and not self.notified and self.was_owner:
                self.notified = True
                await self.notify('🔴 CRITICAL · ডাটাবেস বন্ধ / Database unreachable\n'
                    'SignalFlex ডাটাবেসে যোগাযোগ করতে পারছে না। মেসেজ ফরোয়ার্ডিং থেমে আছে।\n'
                    f'বিস্তারিত: {ORIGIN}/', 'SignalFlex CRITICAL alert')
            return
        down_seconds = round(self.clock()-self.down_since) if self.down_since is not None else 0
        if self.notified:
            await self.notify(f'✅ RESOLVED · ডাটাবেস আবার চালু / Database reachable again · down_seconds: {down_seconds}',
                'SignalFlex alert resolved')
            try:
                await self.pool.execute("""INSERT INTO alerts(kind,details,resolved_at)
                    VALUES('database_unreachable',jsonb_build_object('down_seconds',$1::integer),now())""", down_seconds)
            except Exception:
                pass
        self.failures, self.down_since, self.notified = 0, None, False
        self.was_owner = bool(self.is_owner())
        try:
            self.config = await operational_settings(self.pool)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # Keep the previous channels.

    async def run(self):
        while True:
            await self.step()
            await asyncio.sleep(self.interval)
