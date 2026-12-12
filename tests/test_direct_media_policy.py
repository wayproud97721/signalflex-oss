"""Media filters are explicit per route and must not reopen delivery history."""
import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from signalflex import routing_api
from signalflex.media_policy import allowed_media, policy_sql
from signalflex.migrate import migrate
from signalflex.routing_api import MediaPolicyInput, save_media_policy


@pytest.mark.parametrize('changes', [
    {'source_id': 0}, {'route_id': -1}, {'route_id': True}, {'route_id': '1'},
    {'allowed': ['text', 'text']}, {'allowed': ['unknown']}, {'enabled': True},
])
def test_reject_invalid_filter(changes):
    with pytest.raises(ValidationError):
        MediaPolicyInput(**{'source_id': 1, 'route_id': None, 'allowed': ['text'], **changes})


def test_filter_requires_explicit_target_and_action():
    with pytest.raises(ValidationError):
        MediaPolicyInput(source_id=1, allowed=[])
    with pytest.raises(ValidationError):
        MediaPolicyInput(source_id=1, route_id=None)
    assert MediaPolicyInput(source_id=1, route_id=None, allowed=[]).allowed == []
    assert MediaPolicyInput(source_id=1, route_id=None, allowed=None).allowed is None


@pytest.mark.parametrize('role', ['member', 'manager'])
def test_non_owners_cannot_write_filters(role):
    request = SimpleNamespace(state=SimpleNamespace(principal={'role': role}))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(save_media_policy(MediaPolicyInput(source_id=1, route_id=None, allowed=[]), request))
    assert exc.value.status_code == 403


@pytest.mark.parametrize('sending', [0, 1])
def test_policy_update_waits_for_delivery_and_edit_sends(sending):
    rows = [[], []]
    rows[sending].append({'status': 'sending'})
    conn = SimpleNamespace(fetchrow=AsyncMock(return_value={'copying_restricted': False}),
                           fetchval=AsyncMock(return_value='-13'), fetch=AsyncMock(side_effect=rows))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(routing_api.check_media_mapping(conn, 1, None))
    assert exc.value.status_code == 409


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL required')
def test_opt_in_policy_is_scoped_to_direct_mapping_and_does_not_survive_unmapping(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
    monkeypatch.setattr(routing_api, 'verify_selection', AsyncMock(return_value={'id': 42}))
    monkeypatch.setattr(routing_api, 'delivery_bot_configuration', AsyncMock(return_value=None))

    async def run():
        await migrate()
        conn = await asyncpg.connect(os.environ['TEST_DATABASE_URL'])
        tx = conn.transaction()
        await tx.start()
        try:
            @asynccontextmanager
            async def acquire():
                yield conn

            pool = SimpleNamespace(acquire=acquire, fetch=conn.fetch, fetchrow=conn.fetchrow)
            request = SimpleNamespace(state=SimpleNamespace(principal={'role': 'owner', 'email': 'owner@example.test'}),
                app=SimpleNamespace(state=SimpleNamespace(pool=pool, runtime=SimpleNamespace(lifecycle_lock=asyncio.Lock()))))
            peer = -int(uuid.uuid4().int % 10**12 + 100)
            source = await conn.fetchval("""INSERT INTO sources(title,telegram_peer_id)
                VALUES('Synthetic',$1) RETURNING id""", peer)
            protected = await conn.fetchval("""INSERT INTO sources(title,telegram_peer_id,copying_restricted,enabled)
                VALUES('Protected',$1,true,false) RETURNING id""", peer-1)
            route = await conn.fetchval("""INSERT INTO destination_routes(label,peer_id,all_sources,verified_bot_id)
                VALUES('Backup',$1,true,42) RETURNING id""", peer-2)
            await conn.execute("DELETE FROM app_settings WHERE key='destination'")

            async def save(route_id, allowed, source_id=source):
                body = MediaPolicyInput(source_id=source_id, route_id=route_id, allowed=allowed)
                return await save_media_policy(body, request)

            with pytest.raises(HTTPException) as exc:
                await save(None, ['text'])
            assert exc.value.status_code == 409
            await conn.execute("INSERT INTO app_settings(key,value) VALUES('destination',$1)", str(peer-3))
            with pytest.raises(HTTPException) as exc:
                await save(route, ['text'], protected)
            assert exc.value.status_code == 422
            assert await allowed_media(conn, source, None) is None
            await save(None, ['text', 'photo'])
            await save(None, ['text'])
            await save(route, [])
            assert await allowed_media(conn, source, None) == {'text'}
            assert await allowed_media(conn, source, route) == set()
            expected = await save(route, ['sticker', 'gif', 'poll'])
            state = await routing_api.state(request)
            assert expected in state['media_policies']
            assert state['main']['peer'] == peer-3
            assert state['main']['last_delivery'] is None
            assert next(r for r in state['routes'] if r['id'] == route)['last_delivery'] is None
            # The exact transport subquery must distinguish null main from secondary.
            query = "SELECT " + policy_sql('$2::bigint') + " FROM (SELECT $1::bigint AS source_id) m"
            assert await conn.fetchval(query, source, route) == ['gif', 'poll', 'sticker']
            assert await conn.fetchval(query, source, None) == ['text']
            await save(None, None)
            assert await allowed_media(conn, source, None) is None
            # Existing routes have no authoritative discovery account before their first verified edit.
            assert next(r for r in state['routes'] if r['id'] == route)['discovery_account_id'] is None
            account = await conn.fetchval(
                "INSERT INTO accounts(label,session_secret_ref) VALUES($1,'test') RETURNING id", uuid.uuid4().hex)
            row = await routing_api.save(routing_api.RouteInput(account_id=account, peer_id=peer-2,
                label='Backup', preserve_discovery_account=True), request)
            assert row['discovery_account_id'] is None
            assert await allowed_media(conn, source, route) is None
            with pytest.raises(HTTPException) as exc:
                await save(route, ['gif'])
            assert exc.value.status_code == 409
            await routing_api.save(routing_api.RouteInput(account_id=account, peer_id=peer-2,
                label='Backup', source_ids=[source]), request)
            state = await routing_api.state(request)
            assert next(r for r in state['routes'] if r['id'] == route)['discovery_account_id'] == account
            await conn.execute("DELETE FROM accounts WHERE id=$1", account)
            assert await conn.fetchval("SELECT discovery_account_id IS NULL FROM destination_routes WHERE id=$1", route)
            await save(route, ['audio'])
            await routing_api.delete(route, request)
            assert await allowed_media(conn, source, route) is None
            assert await conn.fetchval("SELECT EXISTS(SELECT 1 FROM audit_events WHERE action=$1)",
                'direct_media_policy_saved:' + MediaPolicyInput(**expected).model_dump_json())
        finally:
            await tx.rollback()
            await conn.close()
    asyncio.run(run())
