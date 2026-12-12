import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from telethon import types

from signalflex.api import app
from signalflex.collector import Collector
from signalflex.media import LEGACY_IMAGE_ERROR
from signalflex.store import PostgresCaptureStore
from test_z_api_privacy import workspace


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_refresh_legacy_error_never_requeues_or_overwrites_receipts(workspace):
    client, _, _, accounts = workspace

    async def run():
        pool = app.state.pool
        peer = -(uuid4().int % 100000000 + 1)
        account = accounts['owner']
        label = await pool.fetchval('UPDATE accounts SET enabled=true WHERE id=$1 RETURNING label', account)
        source = await pool.fetchval("""INSERT INTO sources(title,telegram_peer_id,enabled)
            VALUES('Synthetic',$1,true) RETURNING id""", peer)
        await pool.execute('INSERT INTO account_sources(account_id,source_id) VALUES($1,$2)', account, source)
        mid = await pool.fetchval("""INSERT INTO messages(source_id,telegram_message_id,posted_at,text,captured_by_account_id,media_reference)
            VALUES($1,1,now(),'',$2,'{"kind":"unsupported"}') RETURNING id""", source, account)
        for dest, ids in [(-100, []), (-101, [33])]:
            await pool.execute("""INSERT INTO deliveries(message_id,destination_peer_id,status,last_error,destination_message_ids)
                VALUES($1,$2,'incomplete',$3,$4)""", mid, dest, LEGACY_IMAGE_ERROR, ids)
        msg = SimpleNamespace(id=1, peer_id=types.PeerChat(-peer), media=types.MessageMediaUnsupported())
        reader = SimpleNamespace(get_messages=AsyncMock(return_value=[msg]))
        await Collector(reader, label, {peer}, PostgresCaptureStore(pool, -100)).reconcile_edits(peer)
        rows = await pool.fetch("""SELECT status,last_error FROM deliveries
            WHERE message_id=$1 ORDER BY destination_peer_id DESC""", mid)
        assert [r['status'] for r in rows] == ['incomplete', 'incomplete']
        assert 'Telegram media type Unsupported' in rows[0]['last_error']
        assert rows[1]['last_error'] == LEGACY_IMAGE_ERROR

        await pool.execute("""UPDATE messages SET media_reference='{"kind":"unsupported","category":"poll"}'
            WHERE id=$1""", mid)
        return mid

    mid = client.portal.call(run)
    history = client.get('/api/history?media_kind=poll', headers=workspace[1])
    assert history.status_code == 200
    assert any(r['id'] == mid and r['media_kind'] == 'poll' for r in history.json())
