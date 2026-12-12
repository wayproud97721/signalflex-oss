"""Additive direct forwarding; the primary destination and AI remain unchanged."""
from signalflex.delivery import PermanentFailure
from signalflex.delivery_bot import delivery_bot_configuration

async def routes_for_source(conn, source_id, legacy_peer=None, legacy_thread=None):
    await conn.execute('SELECT pg_advisory_xact_lock(736294102)')
    primary = [{'id': None, 'peer_id': legacy_peer, 'thread_id': legacy_thread}]
    # Copy-restricted sources only reach the primary (AI) route.
    if await conn.fetchval('SELECT copying_restricted FROM sources WHERE id=$1', source_id) is not False:
        return primary
    secondary = await conn.fetch("""SELECT id,peer_id,thread_id FROM destination_routes
        WHERE enabled AND (all_sources OR $1::bigint=ANY(source_ids)) AND peer_id<>$2 ORDER BY id""", source_id, legacy_peer)
    return primary + [dict(row) for row in secondary]

async def assert_route(conn, route_id, peer, thread, source_id=None):
    row = await conn.fetchrow('SELECT * FROM destination_routes WHERE id=$1', route_id)
    bot = await delivery_bot_configuration(conn)
    if (not row or not row['enabled'] or not bot or row['verified_bot_id'] != bot['id']
            or row['peer_id'] != peer or row['thread_id'] != thread
            or (source_id is not None and not row['all_sources'] and source_id not in row['source_ids'])):
        raise PermanentFailure('Destination mapping changed; automatic replay prohibited')
    if source_id is not None and await conn.fetchval(
            'SELECT copying_restricted FROM sources WHERE id=$1', source_id) is not False:
        raise PermanentFailure('Source no longer eligible for direct forwarding')
    return dict(row)
