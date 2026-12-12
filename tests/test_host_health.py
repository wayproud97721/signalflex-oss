from types import SimpleNamespace
from unittest.mock import patch
import httpx
from signalflex.host_health import HostSampler, CoolifyMonitor, DockerStats, attach_usage, overall, from_environment
from signalflex.infra_health import InfrastructureSampler


def proc(root, stat='cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0\ncpu1 50 0 50 400 0 0 0 0\n'):
    root.mkdir(exist_ok=True)
    (root/'stat').write_text(stat)
    (root/'meminfo').write_text('MemTotal:       4000000 kB\nMemFree:  500000 kB\nMemAvailable:   1000000 kB\nSwapTotal: 1000 kB\nSwapFree: 750 kB\n')
    (root/'uptime').write_text('86400.50 1000.00\n')
    (root/'loadavg').write_text('0.50 0.40 0.30 1/200 1234\n')


def test_host_cpu_delta_memory_swap_uptime_load_and_disk(tmp_path):
    proc(tmp_path/'proc');clock=[10.0]
    sampler=HostSampler(tmp_path/'proc',tmp_path,clock=lambda:clock[0])
    with patch('signalflex.host_health.shutil.disk_usage',return_value=SimpleNamespace(total=1000,used=850,free=150)):
        first=sampler.snapshot()
        assert first['cpu']['status']=='warming_up' and first['cpu']['cores']==2
        clock[0]=15;(tmp_path/'proc'/'stat').write_text('cpu  200 0 200 900 0 0 0 0 0 0\ncpu0 1\ncpu1 1\n')
        result=sampler.snapshot()
    assert result['status']=='available'
    assert round(result['cpu']['usage_percent'],6)==round(200/300*100,6)
    assert result['memory']['total_bytes']==4000000*1024
    assert result['memory']['usage_percent']==75
    assert result['swap']['usage_percent']==25
    assert result['uptime_seconds']==86400.5
    assert result['load']=={'1m':0.5,'5m':0.4,'15m':0.3}
    assert result['disk']['usage_percent']==85
    assert 'pid' not in str(result).lower()


def test_host_missing_files_are_unavailable_not_healthy(tmp_path):
    result=HostSampler(tmp_path/'absent').snapshot()
    assert result['status']=='unavailable'
    assert result['disk']['status']=='unconfigured'
    assert result['memory']['usage_percent'] is None


def coolify_transport(status=200):
    def handler(request):
        assert request.headers['authorization']=='Bearer secret-token'
        if status!=200:return httpx.Response(status)
        if request.url.path=='/api/v1/servers':
            return httpx.Response(200,json=[{'name':'main','uuid':'x','ip':'203.0.113.1','settings':{'is_reachable':True,'is_usable':True}}])
        if request.url.path=='/api/v1/resources':
            return httpx.Response(200,json=[
                {'uuid':'app1','environment_id':7,'fqdn':'https://signalflex.example.com,http://x','name':'signalflex','type':'application','status':'running:healthy','environment_variables':[{'value':'leak'}]},
                {'uuid':'db1','environment_id':7,'name':'db','type':'standalone-postgresql','status':'running:unhealthy'},
                {'uuid':'svc1','environment_id':99,'name':'old','type':'service','status':'exited:unhealthy'}])
        if request.url.path=='/api/v1/projects':
            return httpx.Response(200,json=[{'uuid':'p1','name':'SignalFlex','description':'secret-ish'}])
        if request.url.path=='/api/v1/projects/p1/environments':
            return httpx.Response(200,json=[{'id':7,'name':'production','project_id':1}])
        return httpx.Response(200,text='"4.0.0-beta.400"')
    return httpx.MockTransport(handler)


def test_coolify_summary_exposes_only_names_and_states_and_caches():
    clock=[0.0]
    monitor=CoolifyMonitor('http://coolify:8080/','secret-token',transport=coolify_transport(),clock=lambda:clock[0])
    result=monitor.snapshot()
    assert result['status']=='available' and result['version']=='4.0.0-beta.400'
    assert result['servers']==[{'name':'main','reachable':True,'usable':True}]
    assert result['summary']=={'total':3,'running':2,'unhealthy':2,'stopped':1,'projects':2}
    by_name={r['name']:r for r in result['resources']}
    assert by_name['signalflex']['project']=='SignalFlex' and by_name['signalflex']['environment']=='production'
    assert by_name['signalflex']['url']=='https://signalflex.example.com'
    assert by_name['old']['project']=='Other'
    assert [r['name'] for r in result['resources']]==['old','db','signalflex']
    text=str(result)
    assert 'leak' not in text and '203.0.113.1' not in text and 'secret-token' not in text
    assert monitor.snapshot() is result
    clock[0]=20
    assert monitor.snapshot() is not result


def test_coolify_errors_are_reported_without_secrets():
    assert CoolifyMonitor('http://c','secret-token',transport=coolify_transport(401)).snapshot()['status']=='unauthorized'
    assert CoolifyMonitor('http://c','secret-token',transport=coolify_transport(500)).snapshot()['status']=='error'
    def boom(request):raise httpx.ConnectError('down')
    result=CoolifyMonitor('http://c','secret-token',transport=httpx.MockTransport(boom)).snapshot()
    assert result['status']=='unreachable' and 'secret' not in str(result)


def test_overall_worst_of_and_unknown_without_adapters():
    assert overall({'host':{'status':'unconfigured'},'coolify':{'status':'unconfigured'}})['status']=='unknown'
    snap={'host':{'status':'available','cpu':{'usage_percent':50},'memory':{'usage_percent':85},'disk':{'usage_percent':10}},
        'coolify':{'status':'available','servers':[{'name':'main','reachable':True}],'summary':{'unhealthy':0}},
        'service':{'runtime':'running','database':{'status':'up'}}}
    assert overall(snap)=={'status':'warning','reasons':['VPS RAM 85%']}
    snap['coolify']['servers'][0]['reachable']=False
    assert overall(snap)['status']=='critical'
    snap['coolify']['servers'][0]['reachable']=True;snap['host']['memory']['usage_percent']=20
    assert overall(snap)['status']=='healthy'


def test_infrastructure_sampler_uses_configured_adapters(tmp_path,monkeypatch):
    proc(tmp_path/'proc')
    monkeypatch.setenv('HOST_PROC_PATH',str(tmp_path/'proc'));monkeypatch.delenv('HOST_DISK_PATH',raising=False)
    monkeypatch.delenv('COOLIFY_API_URL',raising=False);monkeypatch.delenv('COOLIFY_API_TOKEN',raising=False)
    monkeypatch.delenv('DOCKER_API_URL',raising=False)
    host,coolify,docker=from_environment()
    assert coolify is None and docker is None
    result=InfrastructureSampler(tmp_path,tmp_path,host=host).snapshot()
    assert result['host']['status']=='available' and result['coolify']=={'status':'unconfigured'}


def docker_transport():
    stats={'cpu_stats':{'cpu_usage':{'total_usage':300},'system_cpu_usage':2000},
        'precpu_stats':{'cpu_usage':{'total_usage':100},'system_cpu_usage':1000},
        'memory_stats':{'usage':500,'stats':{'inactive_file':100}}}
    def handler(request):
        if request.url.path=='/containers/json':
            return httpx.Response(200,json=[{'Id':'a'*64,'Names':['/app1-20261125'],'State':'running'},
                {'Id':'b'*64,'Names':['/coolify-proxy'],'State':'running'},{'Id':'c'*64,'Names':['/random'],'State':'running'}])
        assert request.url.path.endswith('/stats') and request.url.params['stream']=='false'
        return httpx.Response(200,json=stats)
    return httpx.MockTransport(handler)


def test_docker_stats_and_usage_attached_per_resource():
    docker=DockerStats('http://proxy:2375',transport=docker_transport())
    stats=docker.snapshot(wait=True)
    assert stats['status']=='available'
    assert stats['containers'][0]=={'name':'app1-20261125','state':'running','cpu_percent':20.0,'memory_bytes':400}
    coolify={'status':'available','resources':[{'name':'signalflex','uuid':'app1'},{'name':'db','uuid':'db1'}]}
    result=attach_usage(coolify,stats)
    assert result['resources'][0]=={'name':'signalflex','containers':1,'cpu_percent':20.0,'memory_bytes':400}
    assert result['resources'][1]['containers']==0 and result['resources'][1]['cpu_percent'] is None
    assert [c['name'] for c in result['system']]==['coolify-proxy']
    assert coolify['resources'][0]['uuid']=='app1'


def test_docker_stats_unreachable_and_background_refresh():
    def boom(request):raise httpx.ConnectError('down')
    docker=DockerStats('http://proxy:2375',transport=httpx.MockTransport(boom))
    assert docker.snapshot(wait=True)['status']=='unreachable'
    assert attach_usage({'status':'unconfigured'},docker.snapshot())=={'status':'unconfigured'}


def test_host_iowait_steal_and_network_rates(tmp_path):
    proc(tmp_path/'proc',stat='cpu  100 0 100 700 50 0 0 50 0 0\ncpu0 1\n');clock=[0.0]
    (tmp_path/'proc'/'net_dev').write_text('Inter-|\n face |\n    lo: 999 0 0 0 0 0 0 0 999 0\n  eth0: 1000 0 0 0 0 0 0 0 2000 0\nveth1: 5 0 0 0 0 0 0 0 5 0\n')
    sampler=HostSampler(tmp_path/'proc',clock=lambda:clock[0])
    assert sampler.snapshot()['network']['status']=='warming_up'
    clock[0]=10
    (tmp_path/'proc'/'stat').write_text('cpu  150 0 150 750 100 0 0 100 0 0\ncpu0 1\n')
    (tmp_path/'proc'/'net_dev').write_text('Inter-|\n face |\n    lo: 99999 0 0 0 0 0 0 0 99999 0\n  eth0: 11000 0 0 0 0 0 0 0 7000 0\nveth1: 9999 0 0 0 0 0 0 0 9999 0\n')
    result=sampler.snapshot()
    assert result['cpu']['iowait_percent']==20 and result['cpu']['steal_percent']==20
    assert result['network']=={'rx_bps':1000.0,'tx_bps':500.0,'status':'available'}
