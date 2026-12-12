from signalflex.infra_history import sample_row, RANGES


def test_sample_row_keeps_host_metrics_and_heaviest_containers():
    snap={'cpu':{'usage_percent':3.5},
        'host':{'cpu':{'usage_percent':60,'iowait_percent':20,'steal_percent':1},'memory':{'usage_percent':50},
            'disk':{'usage_percent':30},'load':{'1m':4.2},'network':{'rx_bps':10,'tx_bps':5}},
        'coolify':{'resources':[{'name':'a','project':'P','cpu_percent':5,'memory_bytes':100},
            {'name':'b','project':'P','cpu_percent':None,'memory_bytes':None},{'name':'c','project':'Q','cpu_percent':40,'memory_bytes':9}],
            'system':[{'name':'coolify-proxy','cpu_percent':1,'memory_bytes':2}]}}
    row=sample_row(snap)
    assert (row['host_cpu'],row['host_iowait'],row['host_steal'],row['load_1m'],row['app_cpu'])==(60,20,1,4.2,3.5)
    assert (row['net_rx_bps'],row['net_tx_bps'])==(10,5)
    assert [c['name'] for c in row['top_containers']]==['c','a','coolify-proxy']
    assert row['top_containers'][2]['project']=='Coolify system'


def test_sample_row_tolerates_missing_adapters_and_ranges_are_bounded():
    row=sample_row({'host':{'status':'unconfigured'},'coolify':{'status':'unconfigured'}})
    assert row['host_cpu'] is None and row['top_containers']==[]
    assert all(span//bucket<=200 for span,bucket in RANGES.values())


import asyncio, os
import asyncpg
import pytest
from signalflex.migrate import migrate
from signalflex.infra_history import store, history


@pytest.mark.skipif(not os.environ.get('TEST_DATABASE_URL'), reason='Dedicated PostgreSQL test database required')
def test_history_buckets_and_top_containers(monkeypatch):
    async def scenario():
        monkeypatch.setenv('DATABASE_URL', os.environ['TEST_DATABASE_URL'])
        await migrate()
        pool=await asyncpg.create_pool(os.environ['TEST_DATABASE_URL'],min_size=1,max_size=2)
        try:
            await pool.execute('DELETE FROM infra_samples')
            row=sample_row({'host':{'cpu':{'usage_percent':40},'load':{'1m':2}},'coolify':{'resources':[{'name':'db','project':'P','cpu_percent':30,'memory_bytes':10}]}})
            await store(pool,row);await store(pool,row)  # Same minute: second insert is ignored.
            await pool.execute("INSERT INTO infra_samples(sampled_at,host_cpu,top_containers) VALUES(now()-interval '30 minutes',80,'[{\"name\":\"db\",\"project\":\"P\",\"cpu\":90}]')")
            result=await history(pool,'1h')
            assert result['samples']==2 and len(result['points'])==2
            assert result['points'][0]['cpu']==80 and result['points'][1]['load']==2
            assert result['top']==[{'name':'db','project':'P','cpu_avg':60.0,'cpu_peak':90.0,'memory_avg':10}]
            assert (await history(pool,'30d'))['samples']==2
        finally:
            await pool.execute('DELETE FROM infra_samples');await pool.close()
    asyncio.run(scenario())
