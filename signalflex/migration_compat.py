"""Explicit, transactional compatibility for unpublished PilotX migration numbering."""

LEGACY_PILOTX = {
    '036_pilotx_export.sql': '037_pilotx_export.sql',
    '037_pilotx_enrichment.sql': '038_pilotx_enrichment.sql',
    '038_pilotx_retry.sql': '039_pilotx_retry.sql',
}
ROUTING_MIGRATION = '036_destination_routes.sql'
# Databases with the old PilotX numbering never ran anything after 039.
LAST_LEGACY_ERA = '040'


def legacy_migrations(local):
    reverse = {new: old for old, new in LEGACY_PILOTX.items()}
    return {reverse.get(name, name): value for name, value in local.items()
            if name != ROUTING_MIGRATION and name < LAST_LEGACY_ERA}


async def upgrade_numbering(conn, local, *, apply=False):
    async with conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(78241021)')
        rows = await conn.fetch('SELECT version,checksum FROM schema_migrations ORDER BY version')
        applied = {row['version']: row['checksum'] for row in rows}
        old = [name for name in LEGACY_PILOTX if name in applied]
        if not old:
            return {'status':'no_legacy_numbering','renamed':[]}
        historical = legacy_migrations(local)
        without_route = sorted(name for name in applied if name != ROUTING_MIGRATION)
        if without_route != sorted(historical)[:len(without_route)]:
            raise ValueError('legacy_migration_chain_mismatch')
        for name, checksum in applied.items():
            expected = local[ROUTING_MIGRATION] if name == ROUTING_MIGRATION else historical.get(name)
            if expected is None or checksum not in expected['accepted']:
                raise ValueError('legacy_migration_checksum_mismatch')
        if any(LEGACY_PILOTX[name] in applied for name in old):
            raise ValueError('ambiguous_pilotx_numbering')
        plan = [[name,LEGACY_PILOTX[name]] for name in old]
        if not apply:
            return {'status':'review_required','renamed':plan,'routing_added':ROUTING_MIGRATION not in applied}
        if ROUTING_MIGRATION not in applied:
            routing = local[ROUTING_MIGRATION]
            await conn.execute(routing['sql'])
            await conn.execute('INSERT INTO schema_migrations(version,checksum) VALUES($1,$2)',
                               ROUTING_MIGRATION,routing['checksum'])
        for old_name,new_name in plan:
            await conn.execute('UPDATE schema_migrations SET version=$1 WHERE version=$2',new_name,old_name)
        return {'status':'upgraded','renamed':plan}
