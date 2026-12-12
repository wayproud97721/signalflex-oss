"""Telegram collection primitives; persistence adapter must commit atomically."""
from typing import Protocol, Callable
import asyncio
import json
from time import monotonic
from contextlib import asynccontextmanager

_edit_locks={}

@asynccontextmanager
async def serialized_edit(peer,message_id):
    key=(peer,message_id)
    lock,count=_edit_locks.get(key,(asyncio.Lock(),0))
    _edit_locks[key]=(lock,count+1)
    try:
        async with lock:yield
    finally:
        _,count=_edit_locks[key]
        if count==1:_edit_locks.pop(key,None)
        else:_edit_locks[key]=(lock,count-1)
from telethon import events, utils, types


def require_group_peer(peer):
    if not isinstance(peer,int) or isinstance(peer,bool) or peer >= 0:
        raise ValueError('Only group and channel sources are permitted')


def require_group_message(peer, message):
    require_group_peer(peer)
    identity = getattr(message,'peer_id',None)
    if not isinstance(identity,(types.PeerChat,types.PeerChannel)) or utils.get_peer_id(identity) != peer:
        raise ValueError('Message is not from the selected group or channel')

# A stable burst needs a confirming history scan. A lone member or trickling
# upload gets a longer quiet period, restarted by every new ID.
ALBUM_QUIET_SECONDS = 0.45
ALBUM_SETTLE_SECONDS = 2
# Telegram albums hold at most ten items; a full album needs no settle wait.
ALBUM_MAX_ITEMS = 10

class CaptureStore(Protocol):
    async def checkpoint(self, account: str, peer: int) -> int | None: ...
    async def initialize(self, account: str, peer: int, message_id: int) -> None: ...
    async def capture_album(self, account: str, peer: int, messages) -> int | None: ...
    async def capture(self, account: str, peer: int, message, *, advance: bool) -> int | None:
        """Deduplicate by peer/message ID; persist message and outbox atomically.
        Advance checkpoint monotonically only for ordered history scans.
        Return committed new logical messages (0 or 1), or None if unknown.
        """
        ...

class Collector:
    def __init__(self, client, account: str, peers: set[int], store: CaptureStore,
                 wake: Callable[[int], None] | None = None):
        self.client = client
        self.account = account
        self.peers = frozenset(p for p in peers if isinstance(p,int) and not isinstance(p,bool) and p<0)
        self.store = store
        self.wake = wake
        self.edit_cursor = {}
        self.edit_seen = {}
        self.last_recovered_count = None
        # Peers whose newest album was still settling: peer -> seconds until
        # it can be committed. The runtime rescans them at that moment rather
        # than at the next periodic full scan.
        self.settle_retry = {}
        self._albums = {}

    def _observe_album(self, peer, group, ids):
        key = (peer, group)
        now = monotonic()
        seen, last, slow = self._albums.get(key, (set(), now, False))
        if not ids <= seen:
            slow = slow or now - last >= 0.15
            seen.update(ids)
            last = now
            self._albums[key] = seen, last, slow
            # Bound stale hints from already checkpointed groups.
            if len(self._albums) > 128:
                self._albums.pop(next(iter(self._albums)))
        window = ALBUM_SETTLE_SECONDS if slow or len(seen) == 1 else ALBUM_QUIET_SECONDS
        if len(seen) == 2:
            # A partial pair on restart has no reliable inter-arrival history.
            window = max(window, 1.0)
        return seen, window - (now - last)

    async def on_message(self, event):
        peer = event.chat_id
        try:
            require_group_message(peer,getattr(event,'message',None))
        except ValueError:
            return
        if peer in self.peers and self.wake:
            # Events are hints, never writes: album members may arrive in
            # separate events and only ordered recovery may commit checkpoints.
            message = event.message
            if getattr(message, 'grouped_id', None) and getattr(message, 'id', None):
                self._observe_album(peer, message.grouped_id, {message.id})
            self.wake(peer)

    async def on_edit(self,event):
        peer=event.chat_id
        try:require_group_message(peer,getattr(event,'message',None))
        except ValueError:return
        if peer not in self.peers:return
        await self.refresh_edit(peer,event.message.id,getattr(event.message,'grouped_id',None))

    async def refresh_edit(self,peer,message_id,group=None):
        # Both accounts share serialization; fetch latest only AFTER the lock.
        async with serialized_edit(peer,message_id):
            latest=await self.client.get_messages(peer,ids=message_id)
            if latest is None:return
            require_group_message(peer,latest)
            await self.store.edit(self.account,peer,latest)

    async def reconcile_edits(self,peer,window_hours=24):
        require_group_peer(peer)
        if peer not in self.peers:raise ValueError('Source not authorized')
        rows=await self.store.edit_candidates(self.account,peer,window_hours,self.edit_cursor.get(peer))
        plan=[]
        clarify = {r['telegram_message_id']: r['id'] for r in rows if r.get('needs_media_detail')}
        for row in rows:
            reference=json.loads(row['media_reference']) if row['media_reference'] else None
            members=reference.get('members',[]) if isinstance(reference,dict) else []
            plan.append((row['id'],[m['message_id'] for m in members] or [row['telegram_message_id']]))
        # One request per 100 messages finds which ones were edited; only those
        # are fetched again under the shared edit lock (latest copy after the
        # lock), instead of one request per message on every reconciliation.
        ids=[i for _,group in plan for i in group]
        stamps={}
        for start in range(0,len(ids),100):
            found=await self.client.get_messages(peer,ids=ids[start:start+100])
            for message in (found if isinstance(found,(list,tuple)) else [found]):
                if message is not None:
                    stamps[message.id]=getattr(message,'edit_date',None)
                    if message.id in clarify:
                        await self.store.clarify_media_error(clarify[message.id], peer, message)
        if len(self.edit_seen)>20000:
            self.edit_seen.clear()
        for row_id,group in plan:
            for message_id in group:
                stamp=stamps.get(message_id)
                # Never-edited messages and edits already reconciled are skipped.
                if stamp is None or self.edit_seen.get((peer,message_id))==stamp:
                    continue
                await self.refresh_edit(peer,message_id)
                self.edit_seen[(peer,message_id)]=stamp
            # Keep completed progress even if the runtime deadline interrupts
            # a later record; never skip an unfinished album.
            self.edit_cursor[peer]=row_id
        self.edit_cursor[peer]=rows[-1]['id'] if len(rows)==100 else None

    def register(self):
        if self.wake is None:
            raise ValueError('Event collection requires an ordered-recovery wake callback')
        self.client.add_event_handler(self.on_edit, events.MessageEdited(chats=list(self.peers)))
        self.client.add_event_handler(self.on_message, events.NewMessage(chats=list(self.peers)))

    def _count_recovered(self, inserted):
        # Alternate adapters without an explicit committed count remain unknown.
        if type(inserted) is not int or inserted not in (0, 1):
            self.last_recovered_count = None
        elif self.last_recovered_count is not None:
            self.last_recovered_count += inserted

    async def recover(self, peer: int):
        self.last_recovered_count = 0
        self.settle_retry.pop(peer, None)
        require_group_peer(peer)
        if peer not in self.peers:
            raise ValueError("Source not authorized")
        entity = await self.client.get_input_entity(peer)
        if not isinstance(entity,(types.InputPeerChat,types.InputPeerChannel)) or utils.get_peer_id(entity) != peer:
            raise ValueError("Unexpected source identity")
        checkpoint = await self.store.checkpoint(self.account, peer)
        if checkpoint is not None:
            # One request: everything after the checkpoint, oldest first. A
            # separate "latest message" request first cost an extra round trip.
            await self._scan_from(peer, entity, checkpoint)
            return
        latest = await self.client.get_messages(entity, limit=1)
        for message in latest:
            require_group_message(peer,message)
        if checkpoint is None:
            if latest and getattr(latest[0], 'grouped_id', None):
                tip = latest[0]
                seen, remaining = self._observe_album(peer, tip.grouped_id, {tip.id})
                if remaining > 0 or max(seen) > tip.id:
                    self.settle_retry[peer] = max(ALBUM_QUIET_SECONDS, remaining)
                    return
                self._albums.pop((peer, tip.grouped_id), None)
            # New selections begin at the current tip. Never flood the destination
            # with the entire history of a newly enabled source.
            await self.store.initialize(self.account, peer, latest[0].id if latest else 0)
            return

    async def _scan_from(self, peer, entity, checkpoint):
        album = []
        count = 0
        async def flush(followed=False):
            if album:
                group = album[0].grouped_id
                ids = {item.id for item in album}
                seen, remaining = self._observe_album(peer, group, ids)
                # An event can precede history visibility. Never advance past
                # a known missing member, even if a subsequent post is visible.
                if any(mid > checkpoint for mid in seen - ids):
                    self.settle_retry[peer] = max(ALBUM_QUIET_SECONDS, remaining)
                    return False
                if not followed and len(ids) < ALBUM_MAX_ITEMS and remaining > 0:
                    self.settle_retry[peer] = remaining
                    return False
                self._count_recovered(await self.store.capture_album(self.account, peer, album))
                self._albums.pop((peer, group), None)
                album.clear()
            return True
        async for message in self.client.iter_messages(
            entity, min_id=checkpoint, reverse=True, limit=110
        ):
            require_group_message(peer,message)
            if message.id <= checkpoint:
                continue
            group = getattr(message,'grouped_id',None)
            if album and group != album[0].grouped_id:
                if not await flush(followed=True):
                    return
            if count >= 100 and not album:
                return
            if group:
                album.append(message)
            else:
                self._count_recovered(await self.store.capture(self.account, peer, message, advance=True))
            count += 1
        # Fewer than 110 results means the scan reached the channel's newest
        # message, so a trailing album is complete once it has settled.
        if album and count < 110:
            await flush()
