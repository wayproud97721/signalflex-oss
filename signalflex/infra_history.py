"""Persistent one-minute infrastructure samples for history charts (kept 30 days)."""
import asyncio
import json
import logging

log = logging.getLogger(__name__)

RANGES = {'1h': (3600, 60), '6h': (21600, 300), '24h': (86400, 900), '7d': (604800, 3600), '30d': (2592000, 14400)}
RETENTION_DAYS = 30
TOP_CONTAINERS = 12


def sample_row(snapshot):
    host = snapshot.get('host') or {}
    cpu = host.get('cpu') or {}
    network = host.get('network') or {}
    usage = []
    coolify = snapshot.get('coolify') or {}
    for resource in coolify.get('resources') or []:
        if resource.get('cpu_percent') is not None or resource.get('memory_bytes') is not None:
            usage.append({'name': resource['name'], 'project': resource.get('project'),
                'cpu': resource.get('cpu_percent'), 'memory': resource.get('memory_bytes')})
    for container in coolify.get('system') or []:
        usage.append({'name': container['name'], 'project': 'Coolify system',
            'cpu': container.get('cpu_percent'), 'memory': container.get('memory_bytes')})
    usage.sort(key=lambda r: -(r['cpu'] or 0))
    return {'host_cpu': cpu.get('usage_percent'), 'host_iowait': cpu.get('iowait_percent'),
        'host_steal': cpu.get('steal_percent'), 'host_memory': (host.get('memory') or {}).get('usage_percent'),
        'host_disk': (host.get('disk') or {}).get('usage_percent'), 'load_1m': (host.get('load') or {}).get('1m'),
        'net_rx_bps': network.get('rx_bps'), 'net_tx_bps': network.get('tx_bps'),
        'app_cpu': (snapshot.get('cpu') or {}).get('usage_percent'), 'top_containers': usage[:TOP_CONTAINERS]}


async def store(pool, row):
    # One row per minute; a second instance during a rolling deploy simply loses the race.
    await pool.execute("""INSERT INTO infra_samples(sampled_at,host_cpu,host_iowait,host_steal,host_memory,host_disk,load_1m,
        net_rx_bps,net_tx_bps,app_cpu,top_containers) VALUES(date_trunc('minute',now()),$1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb)
        ON CONFLICT (sampled_at) DO NOTHING""", row['host_cpu'], row['host_iowait'], row['host_steal'], row['host_memory'],
        row['host_disk'], row['load_1m'], row['net_rx_bps'], row['net_tx_bps'], row['app_cpu'], json.dumps(row['top_containers']))


async def record(pool, snapshot, interval=60):
    """Background loop: snapshot is a sync callable returning the infrastructure payload."""
    ticks = 0
    while True:
        try:
            data = await asyncio.to_thread(snapshot)
            await store(pool, sample_row(data))
            ticks += 1
            if ticks % 60 == 1:
                await pool.execute("DELETE FROM infra_samples WHERE sampled_at < now() - make_interval(days => $1)", RETENTION_DAYS)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning('Infrastructure sample was not recorded', exc_info=True)
        await asyncio.sleep(interval)


def _num(value, digits=2):
    return None if value is None else round(float(value), digits)


async def history(pool, range_key):
    span, bucket = RANGES[range_key]
    rows = await pool.fetch("""SELECT date_bin(make_interval(secs => $2), sampled_at, timestamptz '2000-01-01') AS t,
        avg(host_cpu) cpu, max(host_cpu) cpu_peak, avg(host_iowait) iowait, avg(host_steal) steal, avg(host_memory) memory,
        avg(host_disk) disk, avg(load_1m) load, avg(net_rx_bps) rx, avg(net_tx_bps) tx, avg(app_cpu) app_cpu
        FROM infra_samples WHERE sampled_at >= now() - make_interval(secs => $1) GROUP BY 1 ORDER BY 1""", span, bucket)
    total = await pool.fetchval("SELECT count(*) FROM infra_samples WHERE sampled_at >= now() - make_interval(secs => $1)", span)
    top = await pool.fetch("""SELECT c->>'name' AS name, max(c->>'project') AS project,
        sum(coalesce((c->>'cpu')::float8, 0)) / greatest($2, 1) AS cpu_avg, max((c->>'cpu')::float8) AS cpu_peak,
        avg((c->>'memory')::float8) AS memory_avg
        FROM infra_samples, jsonb_array_elements(top_containers) c
        WHERE sampled_at >= now() - make_interval(secs => $1) GROUP BY 1 ORDER BY cpu_avg DESC LIMIT 10""", span, total)
    return {'range': range_key, 'bucket_seconds': bucket, 'samples': total,
        'points': [{'t': r['t'].isoformat(), 'cpu': _num(r['cpu']), 'cpu_peak': _num(r['cpu_peak']), 'iowait': _num(r['iowait']),
            'steal': _num(r['steal']), 'memory': _num(r['memory']), 'disk': _num(r['disk']), 'load': _num(r['load']),
            'rx': _num(r['rx'], 0), 'tx': _num(r['tx'], 0), 'app_cpu': _num(r['app_cpu'])} for r in rows],
        'top': [{'name': r['name'], 'project': r['project'], 'cpu_avg': _num(r['cpu_avg']), 'cpu_peak': _num(r['cpu_peak']),
            'memory_avg': _num(r['memory_avg'], 0)} for r in top]}
