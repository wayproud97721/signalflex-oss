from pathlib import Path

from scripts.backup_common import TABLES, TABLE_INTRODUCED, local_migrations, manifest_tables


def test_upstream_routing_and_exporter_have_distinct_ordered_migrations():
    names = sorted(path.name for path in Path('migrations').glob('*.sql'))
    assert '036_destination_routes.sql' in names
    assert '037_pilotx_export.sql' in names
    assert '038_pilotx_enrichment.sql' in names
    assert '039_pilotx_retry.sql' in names
    prefixes = [name.split('_')[0] for name in names]
    assert len(prefixes) == len(set(prefixes))


def test_routing_and_exporter_backup_tables_follow_foreign_key_order():
    assert TABLES.index('destination_routes') < TABLES.index('deliveries')
    assert TABLE_INTRODUCED['destination_routes'] == 36
    assert TABLE_INTRODUCED['pilotx_export_activation'] == 37
    assert TABLE_INTRODUCED['pilotx_export_receipts'] == 37
    assert TABLE_INTRODUCED['pilotx_export_identities'] == 38
    assert TABLE_INTRODUCED['pilotx_ai_export_receipts'] == 38


def test_upstream_routing_backup_manifest_does_not_invent_exporter_tables():
    migrations = local_migrations()
    upstream = [name for name in sorted(migrations) if name <= '036_destination_routes.sql']
    manifest = {'migrations': [{'version': name, 'checksum': migrations[name]['checksum']} for name in upstream]}
    tables = manifest_tables(manifest)
    assert 'destination_routes' in tables
    assert not any(name.startswith('pilotx_') for name in tables)


def test_old_exporter_archive_versions_keep_original_table_membership():
    from scripts.backup_common import verified_migrations
    current = local_migrations()
    rename = {'037_pilotx_export.sql':'036_pilotx_export.sql',
              '038_pilotx_enrichment.sql':'037_pilotx_enrichment.sql',
              '039_pilotx_retry.sql':'038_pilotx_retry.sql'}
    legacy = {rename.get(name,name): value for name,value in current.items()
              if name != '036_destination_routes.sql'}
    for stop in ('036_pilotx_export.sql','037_pilotx_enrichment.sql','038_pilotx_retry.sql'):
        versions = [name for name in sorted(legacy) if name <= stop]
        manifest = {'migrations':[{'version':name,'checksum':legacy[name]['checksum']} for name in versions]}
        verified = verified_migrations(manifest)
        assert '036_pilotx_export.sql' in verified
        tables = manifest_tables(manifest)
        assert 'destination_routes' not in tables
        assert 'pilotx_export_receipts' in tables
        assert ('pilotx_ai_export_receipts' in tables) == (stop != '036_pilotx_export.sql')
