from types import SimpleNamespace
from unittest.mock import patch
from signalflex.infra_health import InfrastructureSampler


def write(root,name,value):
    path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(value)


def test_cgroup_v2_actual_deltas_memory_and_filesystem(tmp_path):
    clock=[10.0]
    write(tmp_path,'cpu.stat','usage_usec 1000000\n')
    write(tmp_path,'cpu.max','200000 100000')
    write(tmp_path,'memory.current','500000000')
    write(tmp_path,'memory.max','1000000000')
    sampler=InfrastructureSampler(tmp_path,tmp_path,clock=lambda:clock[0])
    with patch('signalflex.infra_health.shutil.disk_usage',return_value=SimpleNamespace(total=1000,used=250,free=750)):
        first=sampler.snapshot()
        assert first['cpu']['status']=='warming_up'
        assert first['cpu']['usage_percent'] is None
        clock[0]=12;write(tmp_path,'cpu.stat','usage_usec 3000000')
        result=sampler.snapshot()
    assert result['cpu']['usage_percent']==50
    assert result['cpu']['limit_cores']==2
    assert result['memory']['usage_percent']==50
    assert result['disk']['usage_percent']==25
    assert result['disk']['shared_filesystem_possible'] is True
    assert result['host']['status']==result['coolify']['status']=='unconfigured'
    assert result['restarts']['count'] is None
    assert 'pid' not in result['process']


def test_missing_metrics_never_fabricate_healthy_or_host_totals(tmp_path):
    sampler=InfrastructureSampler(tmp_path,tmp_path/'absent')
    result=sampler.snapshot()
    for name in ('cpu','memory','disk'):
        assert result[name]['status']=='unavailable'
    assert result['memory']['limit_bytes'] is None
    assert result['host']=={'status':'unconfigured'}


def test_unlimited_memory_unknown_cpu_capacity_and_stale_delta(tmp_path):
    clock=[1.0]
    write(tmp_path,'cpu.stat','usage_usec 1');write(tmp_path,'cpu.max','max 100000')
    write(tmp_path,'memory.current','123');write(tmp_path,'memory.max','max')
    sampler=InfrastructureSampler(tmp_path,tmp_path,clock=lambda:clock[0])
    first=sampler.snapshot()
    assert first['memory']['used_bytes']==123 and first['memory']['limit_bytes'] is None
    assert first['memory']['usage_percent'] is None
    clock[0]=2
    unlimited=sampler.snapshot()['cpu']
    assert unlimited['limit_cores'] is None and unlimited['basis']=='visible_cpus'
    assert unlimited['usage_percent'] is not None or unlimited['capacity_cores'] is None
    clock[0]=200
    assert sampler.snapshot()['cpu']['status']=='stale'


def test_cgroup_v1_and_reset_counters(tmp_path):
    clock=[1.0]
    write(tmp_path,'cpuacct/cpuacct.usage','1000000000')
    write(tmp_path,'cpu/cpu.cfs_quota_us','100000');write(tmp_path,'cpu/cpu.cfs_period_us','100000')
    write(tmp_path,'memory/memory.usage_in_bytes','250');write(tmp_path,'memory/memory.limit_in_bytes','1000')
    sampler=InfrastructureSampler(tmp_path,tmp_path,clock=lambda:clock[0]);sampler.snapshot()
    clock[0]=2;write(tmp_path,'cpuacct/cpuacct.usage','500000000')
    result=sampler.snapshot()
    assert result['cpu']['usage_percent'] is None
    assert result['memory']['usage_percent']==25
