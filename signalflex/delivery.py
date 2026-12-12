"""Delivery worker foundation. Transport must preserve Telegram content."""
import asyncio
from contextlib import asynccontextmanager
from typing import Protocol

class DeliveryStore(Protocol):
    async def claim(self): ...
    async def delivered(self, job, destination_message_id): ...
    async def retry(self, job, delay_seconds): ...
    async def uncertain(self, job, destination_message_ids=()): ...
    async def failed(self, job, reason): ...

class RetryBeforeSend(Exception):
    """Only raise when transport confirms no message was accepted."""
    def __init__(self, delay_seconds: int):
        self.delay_seconds = delay_seconds

class FloodWait(RetryBeforeSend):
    """Telegram flood limit: nothing was sent; wait, then send in the same order."""


class DeliverySkipped(Exception):
    """Intentionally omitted by destination policy before sending."""

class PermanentFailure(Exception):
    """Content cannot be safely delivered; requires operator attention."""

class IncompleteFailure(PermanentFailure):
    """Required media could not be delivered; never label it complete."""

class MediaChanged(IncompleteFailure):
    def __init__(self, revision, snapshot):
        super().__init__('Source media changed after capture')
        self.revision = revision
        self.snapshot = snapshot


@asynccontextmanager
async def unguarded(job):
    yield

class DeliveryOutcomeUnknown(Exception):
    """An incomplete acknowledgment; retain known IDs without retrying."""
    def __init__(self, destination_message_ids=()):
        self.destination_message_ids = tuple(destination_message_ids)

async def run_worker(store: DeliveryStore, transport, wake: asyncio.Event | None = None):
    if getattr(store, 'parallel', False) is True:
        async with asyncio.TaskGroup() as group:
            for lane in store.lanes():
                group.create_task(run_worker(lane, transport, wake))
        return
    while True:
        flood_pause = 0
        if wake is not None:
            # Clear before claiming so a commit that lands during the claim
            # still wakes the next wait instead of being lost.
            wake.clear()
        job = await store.claim()
        if job is None:
            if wake is None:
                await asyncio.sleep(0.5)
            else:
                # The poll remains as a fallback for retries that come due and
                # for rows written by another process.
                try:
                    async with asyncio.timeout(0.5):
                        await wake.wait()
                except TimeoutError:
                    pass
            continue
        guard_entered = False
        try:
            async with getattr(store,'delivery_guard',unguarded)(job):
                guard_entered = True
                try:
                    destination_id = await transport.send(job)
                except DeliverySkipped as exc:
                    await store.skipped(job, str(exc))
                except FloodWait as exc:
                    if hasattr(store,'release_flood'):
                        # Keep the job's queue position and attempt budget, and
                        # pause the whole worker: later jobs would hit the same limit.
                        await store.release_flood(job)
                        flood_pause = max(1, exc.delay_seconds)
                    else:
                        await store.retry(job, max(1, exc.delay_seconds))
                except RetryBeforeSend as exc:
                    reason=getattr(exc,'reason',None)
                    if reason and hasattr(store,'retry_reason'):
                        await store.retry_reason(job,max(1,exc.delay_seconds),reason)
                    else:
                        await store.retry(job, max(1, exc.delay_seconds))
                except MediaChanged:
                    raise
                except IncompleteFailure as exc:
                    await store.incomplete(job,str(exc))
                except PermanentFailure as exc:
                    await store.failed(job, str(exc))
                except DeliveryOutcomeUnknown as exc:
                    await store.uncertain(job, exc.destination_message_ids)
                except asyncio.CancelledError as exc:
                    ids = getattr(exc,'destination_message_ids',())
                    await asyncio.shield(store.uncertain(job,ids) if ids else store.uncertain(job))
                    raise
                except Exception:
                    await store.uncertain(job)
                else:
                    await store.delivered(job, destination_id)
        except MediaChanged as exc:
            # Revision writes take an exclusive lock. Drop our shared send
            # lock before attempting a refresh, including simultaneous readers.
            if hasattr(store, 'refresh_media'):
                try:
                    await store.refresh_media(job, exc)
                except asyncio.CancelledError:
                    await asyncio.shield(store.release_unstarted(job))
                    raise
            else:
                await store.incomplete(job, str(exc))
        except asyncio.CancelledError:
            if not guard_entered:
                await asyncio.shield(store.release_unstarted(job))
            raise
        if flood_pause:
            await asyncio.sleep(flood_pause)
