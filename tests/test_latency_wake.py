import asyncio
import time
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from telethon import types

from signalflex.collector import Collector, ALBUM_SETTLE_SECONDS
from signalflex.delivery import run_worker


def test_delivery_worker_claims_immediately_when_woken():
    async def scenario():
        wake = asyncio.Event()
        ready = []
        sent = asyncio.get_running_loop().create_future()

        class Store:
            async def claim(self):
                return ready.pop() if ready else None
            async def delivered(self, job, destination_id):
                sent.set_result(time.monotonic())

        async def send(job):
            return 1

        task = asyncio.create_task(run_worker(Store(), SimpleNamespace(send=send), wake))
        await asyncio.sleep(0.05)  # worker is now idle, waiting
        started = time.monotonic()
        ready.append(SimpleNamespace(id=1))
        wake.set()
        finished = await asyncio.wait_for(sent, 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return finished - started

    # Without the wake this waits for the 0.5s idle poll.
    assert asyncio.run(scenario()) < 0.2


def test_settling_album_requests_precise_rescan():
    peer = -1001234567890
    now = datetime.now(timezone.utc)

    def msg(i, age):
        return SimpleNamespace(id=i, grouped_id=99, date=now - timedelta(seconds=age),
                               peer_id=types.PeerChannel(1234567890), message='', media=None)

    album = [msg(11, 1.0), msg(12, 1.0)]

    class Client:
        async def get_input_entity(self, p):
            return types.InputPeerChannel(1234567890, 0)
        async def get_messages(self, entity, limit=1):
            return [album[-1]]
        async def iter_messages(self, entity, **kw):
            for m in album:
                yield m

    captured = []

    class Store:
        async def checkpoint(self, account, p):
            return 10
        async def capture_album(self, account, p, messages):
            captured.append(messages)
            return 1

    collector = Collector(Client(), 'a', {peer}, Store(), lambda p: None)
    asyncio.run(collector.recover(peer))
    assert captured == []
    delay = collector.settle_retry[peer]
    assert 0 < delay <= ALBUM_SETTLE_SECONDS - 0.9
