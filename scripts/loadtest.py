"""Isolated end-to-end load test for the SignalFlex runtime.

Runs the real Runtime, collector, PostgreSQL capture store, delivery worker,
edit worker and Bot API sender against an in-process fake Telegram: no real
Telegram account, bot, group or production database is ever contacted.

Network costs are a model, not a measurement. Defaults (override with env):
  LT_RTT=0.06        round trip VPS <-> Telegram, seconds
  LT_TLS_RTTS=2      extra round trips for a new HTTPS connection (TCP + TLS 1.3)
  LT_PUSH=0.05       Telegram update push delay to the collector account
Bot API processing per method is in BOT_PROCESS below. The fake Bot API also
enforces about 20 messages per minute per group and answers 429 retry_after,
like Telegram does for bots in groups.

Usage (database name must contain "load" or "test"; never production):
  LOADTEST_DATABASE_URL=postgresql://.../sf_load python scripts/loadtest.py representative --minutes 20
  ... burst | restart | duplicates | memory
"""
import argparse
import asyncio
import gc
import itertools
import json
import os
import random
import re
import resource
import sys
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

RTT = float(os.getenv('LT_RTT', '0.06'))
TLS_RTTS = float(os.getenv('LT_TLS_RTTS', '2'))
PUSH = float(os.getenv('LT_PUSH', '0.05'))
MTPROTO_SERVER = 0.02
DOWNLOAD_SECONDS = 0.15        # one photo, about 150 kB, over an open MTProto connection
BOT_PROCESS = {'getMe': 0.01, 'sendMessage': 0.08, 'sendPhoto': 0.25, 'sendDocument': 0.25,
               'sendMediaGroup': 0.45, 'editMessageText': 0.08, 'editMessageCaption': 0.08}
GROUP_LIMIT_PER_MINUTE = int(os.getenv('LT_GROUP_LIMIT', '20'))

DESTINATION = -1009999999999
BOT_ID = 424242
TOKEN = '424242:' + 'L' * 35


def guard_database(url):
    from urllib.parse import urlparse
    name = urlparse(url).path.lstrip('/')
    if not re.search(r'(load|test)', name):
        sys.exit('Refusing: database name must contain "load" or "test" (isolated database only).')


# --------------------------------------------------------------------------- fake Telegram
class World:
    """Fake Telegram cloud: channels, the destination group and the Bot API."""

    def __init__(self):
        self.channels = {}            # peer -> list of messages
        self.subscribers = {}         # peer -> list of FakeClient
        self.ids = {}
        self.grouped = itertools.count(7_000_000)
        self.posted = {}              # token -> monotonic post time
        self.edited = {}              # token -> monotonic edit time
        self.kind = {}
        self.received = []            # (monotonic, method, token list, is_edit)
        self.bot_ids = itertools.count(1)
        self.group_window = []
        self.connections = 0
        self.requests = {}
        self.mtproto_calls = 0
        self.rate_limited = 0
        self.flood_once = set()
        self.last_activity = time.monotonic()       # tokens whose first send gets an MTProto FloodWait

    def peer_message_id(self, peer):
        self.ids[peer] = self.ids.get(peer, 100) + 1
        return self.ids[peer]

    async def dispatch(self, peer, kind, message):
        await asyncio.sleep(PUSH)
        for client in list(self.subscribers.get(peer, ())):
            await client.dispatch(kind, peer, message)

    def post(self, peer, token, *, images=0, entities=True):
        from telethon import types
        now = datetime.now(timezone.utc).replace(microsecond=0)   # Telegram dates are whole seconds
        text = f'Signal {token} BUY XAUUSD 2650 TP 2660 SL 2640'
        ents = [types.MessageEntityBold(offset=0, length=6)] if entities else []
        group = next(self.grouped) if images > 1 else None
        messages = []
        for index in range(max(1, images)):
            mid = self.peer_message_id(peer)
            photo = SimpleNamespace(id=mid * 1000 + 7) if images else None
            messages.append(FakeMessage(mid, peer, now, text if index == 0 else '', ents if index == 0 else [],
                                        photo=photo, grouped_id=group))
        self.channels.setdefault(peer, []).extend(messages)
        self.posted[token] = time.monotonic()
        self.kind[token] = 'album' if images > 1 else 'image' if images else 'text'
        for message in messages:
            asyncio.get_running_loop().create_task(self.dispatch(peer, 'new', message))
        return messages[0]

    def edit(self, peer, message_id, token):
        message = next(m for m in self.channels[peer] if m.id == message_id)
        message.message = message.message.replace('TP 2660', 'TP 2675') + ' (updated)'
        message.edit_date = datetime.now(timezone.utc).replace(microsecond=0)
        self.edited[token] = time.monotonic()
        asyncio.get_running_loop().create_task(self.dispatch(peer, 'edit', message))

    # ---- Bot API
    async def bot_request(self, method, payload, files):
        self.requests[method] = self.requests.get(method, 0) + 1
        await asyncio.sleep(RTT + BOT_PROCESS.get(method, 0.05))
        if method == 'getMe':
            return 200, {'ok': True, 'result': {'id': BOT_ID, 'is_bot': True, 'first_name': 'LoadBot'}}
        now = time.monotonic()
        if method.startswith('send'):
            self.group_window = [t for t in self.group_window if t > now - 60]
            if len(self.group_window) >= GROUP_LIMIT_PER_MINUTE:
                self.rate_limited += 1
                retry = max(1, int(self.group_window[0] + 60 - now) + 1)
                return 429, {'ok': False, 'error_code': 429, 'description': 'Too Many Requests',
                             'parameters': {'retry_after': retry}}
        text = ''
        if method == 'sendMessage':
            text = payload.get('text', '')
        elif method == 'sendMediaGroup':
            text = ' '.join(m.get('caption', '') for m in json.loads(payload['media']))
        else:
            text = payload.get('caption', '')
        tokens = re.findall(r'Signal (T\d+)', text)
        is_edit = text.startswith('Edited')
        count = len(json.loads(payload['media'])) if method == 'sendMediaGroup' else 1
        if method.startswith('send'):
            self.group_window.extend([now] * count)
        self.received.append((now, method, tokens, is_edit))
        self.last_activity = now
        def result():
            return {'message_id': next(self.bot_ids), 'from': {'id': BOT_ID, 'is_bot': True},
                    'chat': {'id': DESTINATION}}
        if method == 'sendMediaGroup':
            return 200, {'ok': True, 'result': [result() for _ in range(count)]}
        return 200, {'ok': True, 'result': result()}


WORLD = World()
TOKENS = itertools.count(1)


class FakeMessage:
    def __init__(self, mid, peer, date, text, entities, *, photo=None, grouped_id=None):
        from telethon import types
        self.id = mid
        self.peer_id = types.PeerChannel(int(str(-peer)[3:]))
        self.date = date
        self.message = text
        self.entities = entities
        self.photo = photo
        self.document = None
        self.media = SimpleNamespace(photo=photo, ttl_seconds=None) if photo else None
        self.grouped_id = grouped_id
        self.noforwards = False
        self.reply_to = None
        self.edit_date = None


class FakeTelegramClient:
    """Telethon client stand-in with modelled MTProto latency."""

    def __init__(self, session, api_id, api_hash):
        self.label = session
        self.handlers = []

    async def _rtt(self):
        WORLD.mtproto_calls += 1
        await asyncio.sleep(RTT + MTPROTO_SERVER)

    async def connect(self):
        await asyncio.sleep(3 * RTT)

    async def is_user_authorized(self):
        return True

    async def get_dialogs(self):
        await self._rtt()

    async def disconnect(self):
        for peers in WORLD.subscribers.values():
            if self in peers:
                peers.remove(self)

    def add_event_handler(self, callback, event):
        from telethon import events
        kind = 'edit' if isinstance(event, events.MessageEdited) else 'new'
        for peer in event.chats or []:
            subs = WORLD.subscribers.setdefault(peer, [])
            if self not in subs:
                subs.append(self)
        self.handlers.append((kind, callback))

    async def dispatch(self, kind, peer, message):
        for handler_kind, callback in self.handlers:
            if handler_kind == kind:
                await callback(SimpleNamespace(chat_id=peer, message=message))

    async def get_input_entity(self, peer):
        from telethon import types
        return types.InputPeerChannel(int(str(-peer)[3:]), 0)

    async def get_entity(self, peer):
        return SimpleNamespace(id=peer, noforwards=False)

    @staticmethod
    def _peer(entity):
        from telethon import utils, types
        if isinstance(entity, int):
            return entity
        return utils.get_peer_id(types.PeerChannel(entity.channel_id)) if hasattr(entity, 'channel_id') else entity.id

    async def get_messages(self, entity, limit=None, ids=None, **kw):
        if 'FLOOD' in self.label and random.random() < 0.0:
            pass
        await self._rtt()
        messages = WORLD.channels.get(self._peer(entity), [])
        if ids is not None:
            single = not isinstance(ids, (list, tuple))
            wanted = [ids] if single else list(ids)
            for message in messages:
                token = re.search(r'Signal (T\d+)', message.message or '')
                if token and token.group(1) in WORLD.flood_once and message.id in wanted:
                    WORLD.flood_once.discard(token.group(1))
                    from telethon import errors
                    error = errors.FloodWaitError(request=None, capture=3)
                    raise error
            found = {m.id: m for m in messages}
            result = [found.get(i) for i in wanted]
            return result[0] if single else result
        return list(reversed(messages[-(limit or 1):]))

    async def iter_messages(self, entity, min_id=0, max_id=0, reverse=False, limit=None, **kw):
        await self._rtt()
        messages = [m for m in WORLD.channels.get(self._peer(entity), [])
                    if m.id > (min_id or 0) and (not max_id or m.id < max_id)]
        if not reverse:
            messages = list(reversed(messages))
        for message in messages[:limit]:
            yield message

    async def download_media(self, message, file=None, progress_callback=None):
        await asyncio.sleep(DOWNLOAD_SECONDS)
        path = Path(file) / f'photo_{message.id}.jpg'
        data = b'\xff\xd8\xff' + os.urandom(150_000)
        path.write_bytes(data)
        if progress_callback:
            progress_callback(len(data), len(data))
        return str(path)


class FakeAsyncClient:
    """httpx.AsyncClient stand-in: a new client pays a TCP+TLS handshake once."""

    def __init__(self, *args, **kwargs):
        self.connected = False
        self.is_closed = False
        self.limits = kwargs.get('limits')
        self.last_used = 0.0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    async def aclose(self):
        self.is_closed = True
        self.connected = False

    async def post(self, url, json=None, data=None, files=None, **kw):
        # An idle keep-alive connection is closed after the client's expiry.
        limits = kw.get('limits') or getattr(self, 'limits', None)
        expiry = getattr(limits, 'keepalive_expiry', 5.0) if limits else 5.0
        if self.connected and time.monotonic() - self.last_used > expiry:
            self.connected = False
        self.last_used = time.monotonic()
        if not self.connected:
            WORLD.connections += 1
            await asyncio.sleep(TLS_RTTS * RTT)
            self.connected = True
        method = url.rsplit('/', 1)[-1]
        if files:
            for _, value in files.items():
                value[1].read()
        status, body = await WORLD.bot_request(method, json if json is not None else data, files)
        return SimpleNamespace(status_code=status, json=lambda body=body: body)


# --------------------------------------------------------------------------- setup
def install_fakes():
    import httpx
    import signalflex.runtime as runtime_module
    runtime_module.TelegramClient = FakeTelegramClient
    runtime_module.StringSession = lambda value: value
    httpx.AsyncClient = FakeAsyncClient
    import signalflex.bot_delivery as bot_delivery
    bot_delivery.httpx.AsyncClient = FakeAsyncClient


async def seed(pool, accounts, sources_per_account):
    from signalflex.secrets import encrypt
    await pool.execute('''TRUNCATE alerts,edit_jobs,message_revisions,deliveries,messages,checkpoints,
        recovery_runs,recovery_events,account_sources,account_sessions,account_assignments,accounts,sources,app_settings
        RESTART IDENTITY CASCADE''')
    owner = await pool.fetchval("SELECT id FROM team_users WHERE role='owner'")
    if owner is None:
        owner = await pool.fetchval("INSERT INTO team_users(email,role) VALUES('owner@loadtest.invalid','owner') RETURNING id")
    peers = []
    for a in range(accounts):
        label = f'loadacct{a}'
        account = await pool.fetchval("INSERT INTO accounts(label,session_secret_ref,owner_user_id) VALUES($1,$1,$2) RETURNING id",
                                      label, owner)
        await pool.execute('INSERT INTO account_sessions(account_id,encrypted_session,telegram_user_id) VALUES($1,$2,$3)',
                           account, encrypt(label), 900000 + a)
        for s in range(sources_per_account):
            peer = -1001000000000 - (a * 100 + s)
            source = await pool.fetchval("INSERT INTO sources(telegram_peer_id,title) VALUES($1,$2) RETURNING id",
                                         peer, f'Load channel {a}-{s}')
            await pool.execute('INSERT INTO account_sources VALUES($1,$2)', account, source)
            peers.append(peer)
    settings = {
        'telegram_api': encrypt(json.dumps({'id': 1, 'hash': 'x' * 32})),
        'destination': str(DESTINATION),
        'enabled': 'true',
        'delivery_bot': encrypt(json.dumps({'token': TOKEN, 'id': BOT_ID, 'username': 'loadbot', 'name': 'LoadBot'})),
        'delivery_bot_destination_verified': json.dumps({'bot_id': BOT_ID, 'peer_id': DESTINATION}),
        'external_effects_suspended': 'true',
    }
    for key, value in settings.items():
        await pool.execute('INSERT INTO app_settings(key,value) VALUES($1,$2)', key, value)
    return peers


async def start_runtime(pool):
    from signalflex.runtime import Runtime
    runtime = Runtime(pool)
    runtime.watcher = asyncio.create_task(runtime.watch())
    print('starting runtime', file=sys.stderr)
    async with asyncio.timeout(60):
        while runtime.status != 'running':
            await asyncio.sleep(0.1)
    # Every collector must have initialized its checkpoint at the channel tip.
    async with asyncio.timeout(60):
        while await pool.fetchval('SELECT count(*) FROM checkpoints') < await pool.fetchval('SELECT count(*) FROM account_sources'):
            await asyncio.sleep(0.1)
    return runtime


# --------------------------------------------------------------------------- measurement
def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def summarize(label):
    first = {}
    edits = {}
    copies = {}
    for at, method, tokens, is_edit in WORLD.received:
        for token in set(tokens):
            if is_edit:
                edits.setdefault(token, at)
            else:
                copies[token] = copies.get(token, 0) + 1
                first.setdefault(token, at)
    by_kind = {}
    for token, posted in WORLD.posted.items():
        if token in first:
            by_kind.setdefault(WORLD.kind[token], []).append(first[token] - posted)
    edit_lat = [edits[t] - WORLD.edited[t] for t in WORLD.edited if t in edits]
    out = {'label': label, 'posted': len(WORLD.posted), 'delivered': len(first),
           'missing': sorted(set(WORLD.posted) - set(first)),
           'duplicates': sorted(t for t, c in copies.items() if c > 1),
           'edits_posted': len(WORLD.edited), 'edits_delivered': len(edit_lat),
           'bot_429': WORLD.rate_limited, 'https_connections': WORLD.connections,
           'bot_requests': dict(WORLD.requests), 'mtproto_calls': WORLD.mtproto_calls}
    for kind, values in sorted(by_kind.items()) + [('edit', edit_lat), ('all', [v for vs in by_kind.values() for v in vs])]:
        if values:
            out[kind] = {'n': len(values), 'p50': round(percentile(values, .5), 3),
                         'p95': round(percentile(values, .95), 3), 'max': round(max(values), 3)}
    return out


def rss_mb():
    with open('/proc/self/status') as f:
        for line in f:
            if line.startswith('VmRSS'):
                return int(line.split()[1]) / 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


# --------------------------------------------------------------------------- workloads
async def traffic(peers, count, mean_gap, *, edit_share=0.1, image_share=0.2, album_share=0.05, seed_value=7):
    rng = random.Random(seed_value)
    tokens = TOKENS
    sent = []
    for _ in range(count):
        peer = rng.choice(peers)
        roll = rng.random()
        token = f'T{next(tokens)}'
        delivered = {t for _, _, ts, e in WORLD.received if not e for t in ts}
        # Edits target signals already delivered (an edit before delivery is
        # simply carried in the first send, with no separate Edited reply).
        candidates = [item for item in sent[-30:] if item[2] in delivered and item[2] not in WORLD.edited
                      and WORLD.kind[item[2]] == 'text']
        if candidates and roll < edit_share:
            old_peer, old_id, old_token = rng.choice(candidates)
            WORLD.edit(old_peer, old_id, old_token)
        else:
            images = rng.randint(2, 4) if roll < edit_share + album_share else 1 if roll < edit_share + album_share + image_share else 0
            message = WORLD.post(peer, token, images=images)
            sent.append((peer, message.id, token))
        await asyncio.sleep(rng.expovariate(1 / mean_gap) if mean_gap else 0)
    return sent


async def wait_drained(pool, timeout=600):
    last = 0
    async with asyncio.timeout(timeout):
        while True:
            busy = await pool.fetchval("""SELECT (SELECT count(*) FROM deliveries WHERE status IN ('pending','sending'))
                + (SELECT count(*) FROM edit_jobs WHERE status IN ('pending','sending'))""")
            undelivered = set(WORLD.posted) - {t for _, _, ts, e in WORLD.received if not e for t in ts}
            edits_done = len({t for _, _, ts, e in WORLD.received if e for t in ts} & set(WORLD.edited)) >= len(WORLD.edited)
            if not busy and not undelivered and (edits_done or time.monotonic() - WORLD.last_activity > 30):
                return
            if time.monotonic() - last > 10 and os.getenv('LT_DEBUG'):
                last = time.monotonic()
                rows = await pool.fetch('SELECT status,count(*) FROM deliveries GROUP BY 1')
                print('waiting', busy, len(undelivered), sorted(undelivered)[:5], [tuple(r) for r in rows], file=sys.stderr)
            await asyncio.sleep(0.5)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('scenario', choices=['representative', 'burst', 'restart', 'duplicates', 'memory'])
    parser.add_argument('--minutes', type=float, default=10)
    parser.add_argument('--accounts', type=int, default=3)
    parser.add_argument('--sources', type=int, default=2)
    parser.add_argument('--rate', type=float, default=200, help='messages per hour')
    parser.add_argument('--out')
    args = parser.parse_args()
    url = os.environ['LOADTEST_DATABASE_URL']
    guard_database(url)
    os.environ['DATABASE_URL'] = url
    from cryptography.fernet import Fernet
    os.environ.setdefault('SESSION_ENCRYPTION_KEY', Fernet.generate_key().decode('ascii'))
    install_fakes()
    import asyncpg
    from signalflex.migrate import migrate
    await migrate()
    pool = await asyncpg.create_pool(url, min_size=2, max_size=20)
    peers = await seed(pool, args.accounts, args.sources)
    runtime = await start_runtime(pool)
    extra = {}
    started = time.monotonic()
    if args.scenario == 'memory':
        tracemalloc.start()
    rss_start = rss_mb()
    try:
        if args.scenario == 'representative':
            count = int(args.rate * args.minutes / 60)
            await traffic(peers, count, 3600 / args.rate)
        elif args.scenario == 'burst':
            # 60 signals in about 30 seconds across every channel and account.
            await traffic(peers, 60, 0.5, edit_share=0.1)
        elif args.scenario == 'duplicates':
            sent = await traffic(peers, 40, 0.3, edit_share=0)
            # Replay every new-message event twice and force full rescans.
            for peer, mid, _ in sent:
                message = next(m for m in WORLD.channels[peer] if m.id == mid)
                for _ in range(2):
                    await WORLD.dispatch(peer, 'new', message)
            for label in list(runtime.tasks):
                runtime.request_recovery(label)
            WORLD.flood_once.update({'T41', 'T42'})
            await traffic(peers, 10, 0.3, edit_share=0, seed_value=99)
        elif args.scenario == 'restart':
            # Stop the whole runtime mid-load (as a redeploy would), then start a new one.
            task = asyncio.create_task(traffic(peers, 80, 0.25, edit_share=0.05))
            await asyncio.sleep(8)
            await runtime.close()
            stopped = time.monotonic()
            await asyncio.sleep(5)
            runtime = await start_runtime(pool)
            extra['restart_seconds'] = round(time.monotonic() - stopped, 1)
            await task
        elif args.scenario == 'memory':
            os.environ['LT_GROUP_LIMIT'] = '100000'
            WORLD_limit = GROUP_LIMIT_PER_MINUTE
            globals()['GROUP_LIMIT_PER_MINUTE'] = 10 ** 6
            samples = []
            baseline = None
            for round_index in range(5):
                await traffic(peers, 300, 0.02, edit_share=0.1, seed_value=round_index)
                await wait_drained(pool)
                gc.collect()
                samples.append((round(rss_mb(), 1), round(tracemalloc.get_traced_memory()[0] / 1e6, 2)))
                snapshot = tracemalloc.take_snapshot().filter_traces([tracemalloc.Filter(False, __file__)])
                if baseline is None:
                    baseline = snapshot
            extra['memory_after_each_300'] = samples
            # Growth after the first round, excluding this harness's own records
            # of every fake message (the fake Telegram keeps all of them).
            growth = snapshot.compare_to(baseline, 'lineno')[:8]
            extra['memory_growth_top'] = [f'{g.traceback[0].filename.split("site-packages/")[-1]}:{g.traceback[0].lineno} {g.size_diff/1e3:+.0f} kB'
                                          for g in growth]
            globals()['GROUP_LIMIT_PER_MINUTE'] = WORLD_limit
        await wait_drained(pool)
        status = await pool.fetch('SELECT status,count(*) FROM deliveries GROUP BY 1 ORDER BY 1')
        extra['delivery_status'] = {r['status']: r['count'] for r in status}
        edits = await pool.fetch('SELECT status,count(*) FROM edit_jobs GROUP BY 1 ORDER BY 1')
        extra['edit_status'] = {r['status']: r['count'] for r in edits}
        extra['db_duplicate_messages'] = await pool.fetchval(
            'SELECT count(*) FROM (SELECT source_id,telegram_message_id FROM messages GROUP BY 1,2 HAVING count(*)>1) x')
        extra['alerts'] = {r['kind']: r['count'] for r in await pool.fetch('SELECT kind,count(*) FROM alerts GROUP BY 1')}
    finally:
        await runtime.close()
        await pool.close()
    result = summarize(args.scenario)
    result.update(extra)
    result['wall_seconds'] = round(time.monotonic() - started, 1)
    result['rss_mb_start_end'] = (round(rss_start, 1), round(rss_mb(), 1))
    result['model'] = {'rtt': RTT, 'tls_rtts': TLS_RTTS, 'push': PUSH, 'group_limit_per_min': GROUP_LIMIT_PER_MINUTE}
    text = json.dumps(result, indent=1, default=str)
    print(text)
    if args.out:
        Path(args.out).write_text(text)


if __name__ == '__main__':
    asyncio.run(main())
