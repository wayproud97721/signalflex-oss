"""Optional whole-VPS and Coolify status adapters.

Both are off unless explicitly configured, so nothing is ever inferred healthy:
- HOST_PROC_PATH: read-only bind of the host's /proc (e.g. /host/proc).
- HOST_DISK_PATH: any read-only bind of a directory on the host root filesystem.
- COOLIFY_API_URL + COOLIFY_API_TOKEN: a read-only Coolify API token.
- DOCKER_API_URL: an allowlisting Docker socket proxy that only permits
  GET /containers/json and GET /containers/{id}/stats (per-app CPU/RAM).
Only aggregate numbers and resource names/states are returned; no process list,
command lines, environment variables, IPs or Coolify secrets are read or exposed.
"""
from datetime import datetime, timezone
from pathlib import Path
import copy
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx


def _percent(part, whole):
    return part/whole*100 if whole else None


class HostSampler:
    def __init__(self, proc_path, disk_path=None, clock=time.monotonic):
        self.proc=Path(proc_path)
        self.disk_path=Path(disk_path) if disk_path else None
        self.clock=clock
        self.previous=None
        self.previous_network=None
        self.lock=threading.Lock()

    def read(self, name):
        return (self.proc/name).read_text(encoding='ascii')

    def cpu_counters(self):
        lines=self.read('stat').splitlines()
        values=[int(v) for v in lines[0].split()[1:9]]
        if len(values)<4 or lines[0].split()[0]!='cpu':raise ValueError('Invalid host CPU counters')
        idle=values[3]+(values[4] if len(values)>4 else 0)
        cores=sum(1 for line in lines if line.startswith('cpu') and line[3:4].isdigit())
        iowait=values[4] if len(values)>4 else 0
        steal=values[7] if len(values)>7 else 0
        return sum(values),idle,cores or None,iowait,steal

    def network_counters(self):
        """Bytes received/sent on the host's real interfaces (Docker bridges and veth pairs excluded)."""
        rx=tx=0;seen=False
        for line in self.read('net_dev').splitlines()[2:]:
            name,_,data=line.partition(':')
            name=name.strip()
            if not data or name=='lo' or name.startswith(('docker','veth','br-','virbr','cni','flannel','tailscale','wg')):continue
            fields=data.split()
            rx+=int(fields[0]);tx+=int(fields[8]);seen=True
        if not seen:raise ValueError('No host network interfaces')
        return rx,tx

    def snapshot(self):
        with self.lock:return self._snapshot()

    def _snapshot(self):
        result={'status':'available',
            'cpu':{'usage_percent':None,'cores':None,'status':'unavailable'},
            'memory':{'total_bytes':None,'used_bytes':None,'available_bytes':None,'usage_percent':None,'status':'unavailable'},
            'swap':{'total_bytes':None,'used_bytes':None,'usage_percent':None,'status':'unavailable'},
            'disk':{'total_bytes':None,'used_bytes':None,'free_bytes':None,'usage_percent':None,'status':'unconfigured' if self.disk_path is None else 'unavailable'},
            'load':None,'uptime_seconds':None,'network':{'rx_bps':None,'tx_bps':None,'status':'unavailable'}}
        now=self.clock()
        try:
            total,idle,cores,iowait,steal=self.cpu_counters()
            cpu=result['cpu'];cpu.update(cores=cores,status='warming_up',iowait_percent=None,steal_percent=None)
            if self.previous is not None:
                before,old_total,old_idle,old_iowait,old_steal=self.previous
                elapsed,delta=now-before,total-old_total
                if elapsed>120:cpu['status']='stale'
                elif delta>0 and idle>=old_idle:
                    share=lambda new,old:max(0,min(100,(new-old)/delta*100))
                    cpu.update(usage_percent=max(0,min(100,(1-(idle-old_idle)/delta)*100)),status='available',
                        iowait_percent=share(iowait,old_iowait),steal_percent=share(steal,old_steal))
            self.previous=(now,total,idle,iowait,steal)
        except (OSError,ValueError,IndexError):
            self.previous=None
        try:
            rx,tx=self.network_counters()
            network=result['network'];network['status']='warming_up'
            if self.previous_network is not None:
                before,old_rx,old_tx=self.previous_network
                elapsed=now-before
                if 0<elapsed<=300 and rx>=old_rx and tx>=old_tx:
                    network.update(rx_bps=(rx-old_rx)/elapsed,tx_bps=(tx-old_tx)/elapsed,status='available')
            self.previous_network=(now,rx,tx)
        except (OSError,ValueError,IndexError):
            self.previous_network=None
        try:
            info={}
            for line in self.read('meminfo').splitlines():
                key,_,rest=line.partition(':')
                info[key]=int(rest.split()[0])*1024
            total=info['MemTotal'];available=info.get('MemAvailable',info.get('MemFree',0))
            if total<=0:raise ValueError('Invalid host memory')
            result['memory'].update(total_bytes=total,available_bytes=available,used_bytes=total-available,
                usage_percent=_percent(total-available,total),status='available')
            swap_total=info.get('SwapTotal',0);swap_used=swap_total-info.get('SwapFree',0)
            result['swap'].update(total_bytes=swap_total,used_bytes=swap_used,usage_percent=_percent(swap_used,swap_total),
                status='available' if swap_total else 'none')
        except (OSError,ValueError,KeyError,IndexError):pass
        try:
            result['uptime_seconds']=float(self.read('uptime').split()[0])
        except (OSError,ValueError,IndexError):pass
        try:
            one,five,fifteen=(float(v) for v in self.read('loadavg').split()[:3])
            result['load']={'1m':one,'5m':five,'15m':fifteen}
        except (OSError,ValueError):pass
        if self.disk_path is not None:
            try:
                disk=shutil.disk_usage(self.disk_path)
                if disk.total<=0:raise ValueError('Invalid host filesystem size')
                result['disk'].update(total_bytes=disk.total,used_bytes=disk.used,free_bytes=disk.free,
                    usage_percent=_percent(disk.used,disk.total),status='available')
            except (OSError,ValueError):pass
        if all(result[k]['status'] in ('unavailable','unconfigured') for k in ('cpu','memory','disk')) and result['uptime_seconds'] is None:
            result['status']='unavailable'
        return result


def _state(raw):
    state,_,health=str(raw or 'unknown').partition(':')
    return state.strip().lower() or 'unknown',(health.strip().lower() or 'unknown')


class CoolifyMonitor:
    """Polls a read-only Coolify API token; results are cached to spare the panel."""
    def __init__(self, base_url, token, ttl=15, timeout=4, transport=None, clock=time.monotonic):
        self.base_url=base_url.rstrip('/')
        self.token=token
        self.ttl=ttl
        self.timeout=timeout
        self.transport=transport
        self.clock=clock
        self.cached=None
        self.cached_at=None
        self.environment_map=None
        self.environment_map_at=0
        self.lock=threading.Lock()

    def fetch(self):
        checked=datetime.now(timezone.utc).isoformat()
        headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'}
        try:
            with httpx.Client(base_url=self.base_url,headers=headers,timeout=self.timeout,transport=self.transport,follow_redirects=False) as client:
                servers=client.get('/api/v1/servers');resources=client.get('/api/v1/resources')
                version=client.get('/api/v1/version')
                environments=self.environments(client)
        except httpx.HTTPError:
            return {'status':'unreachable','checked_at':checked}
        if 401 in (servers.status_code,resources.status_code) or 403 in (servers.status_code,resources.status_code):
            return {'status':'unauthorized','checked_at':checked}
        if servers.status_code!=200 or resources.status_code!=200:
            return {'status':'error','checked_at':checked,'http_status':max(servers.status_code,resources.status_code)}
        try:
            server_rows,resource_rows=servers.json(),resources.json()
            if not isinstance(server_rows,list) or not isinstance(resource_rows,list):raise ValueError
        except ValueError:
            return {'status':'invalid_response','checked_at':checked}
        result_servers=[]
        for row in server_rows:
            if not isinstance(row,dict):continue
            settings=row.get('settings') if isinstance(row.get('settings'),dict) else {}
            reachable=row.get('is_reachable',settings.get('is_reachable'))
            usable=row.get('is_usable',settings.get('is_usable'))
            result_servers.append({'name':str(row.get('name') or 'server'),
                'reachable':bool(reachable) if reachable is not None else None,
                'usable':bool(usable) if usable is not None else None})
        result_resources=[]
        for row in resource_rows:
            if not isinstance(row,dict):continue
            state,health=_state(row.get('status'))
            project,environment=environments.get(row.get('environment_id'),(None,None))
            result_resources.append({'name':str(row.get('name') or 'resource'),'type':str(row.get('type') or 'resource'),
                'state':state,'health':health,'project':project or 'Other','environment':environment,
                'url':_public_url(row.get('fqdn')),'uuid':str(row.get('uuid') or '')[:64] or None})
        result_resources.sort(key=lambda r:(r['project'].lower(),r['state']=='running' and r['health']!='unhealthy',r['name'].lower()))
        running=sum(r['state']=='running' for r in result_resources)
        unhealthy=sum(r['health']=='unhealthy' or r['state'] in ('degraded','restarting') for r in result_resources)
        stopped=sum(r['state'] in ('exited','stopped') for r in result_resources)
        out={'status':'available','checked_at':checked,'servers':result_servers,'resources':result_resources,
            'summary':{'total':len(result_resources),'running':running,'unhealthy':unhealthy,'stopped':stopped,
                'projects':len({r['project'] for r in result_resources})}}
        if version.status_code==200:
            text=version.text.strip().strip('"')
            if 0<len(text)<=40:out['version']=text
        return out

    def environments(self, client):
        """environment_id -> (project, environment) names; cached longer since projects rarely change."""
        now=self.clock()
        if self.environment_map is not None and now-self.environment_map_at<300:return self.environment_map
        mapping={}
        try:
            projects=client.get('/api/v1/projects')
            rows=projects.json() if projects.status_code==200 else []
            for project in rows if isinstance(rows,list) else []:
                if not isinstance(project,dict) or not project.get('uuid'):continue
                envs=client.get(f"/api/v1/projects/{project['uuid']}/environments")
                env_rows=envs.json() if envs.status_code==200 else []
                for env in env_rows if isinstance(env_rows,list) else []:
                    if isinstance(env,dict) and env.get('id') is not None:
                        mapping[env['id']]=(str(project.get('name') or 'Project'),str(env.get('name') or 'production'))
        except (httpx.HTTPError,ValueError):
            return self.environment_map or {}
        self.environment_map,self.environment_map_at=mapping,now
        return mapping

    def snapshot(self):
        with self.lock:
            now=self.clock()
            if self.cached is None or self.cached_at is None or now-self.cached_at>=self.ttl:
                self.cached=self.fetch();self.cached_at=now
            return self.cached


def _public_url(fqdn):
    for value in str(fqdn or '').split(','):
        value=value.strip()
        if value.startswith(('https://','http://')) and len(value)<=200:return value
    return None


def _cpu_percent(stats):
    """Share of the whole host's CPU (0-100), comparable with the VPS CPU gauge."""
    try:
        cpu,pre=stats['cpu_stats'],stats['precpu_stats']
        delta=cpu['cpu_usage']['total_usage']-pre['cpu_usage']['total_usage']
        system=cpu['system_cpu_usage']-pre['system_cpu_usage']
        return max(0.0,min(100.0,delta/system*100)) if delta>=0 and system>0 else None
    except (KeyError,TypeError):
        return None


def _memory_bytes(stats):
    memory=stats.get('memory_stats') or {}
    usage=memory.get('usage')
    if not isinstance(usage,int):return None
    detail=memory.get('stats') or {}
    return max(0,usage-int(detail.get('inactive_file',detail.get('total_inactive_file',0)) or 0))


class DockerStats:
    """Per-container CPU/RAM through an allowlisting socket proxy, refreshed in the background."""
    def __init__(self, base_url, interval=10, timeout=6, workers=8, transport=None, clock=time.monotonic):
        self.base_url=base_url.rstrip('/')
        self.interval=interval
        self.timeout=timeout
        self.workers=workers
        self.transport=transport
        self.clock=clock
        self.cached={'status':'warming_up','containers':[]}
        self.cached_at=None
        self.refreshing=False
        self.lock=threading.Lock()

    def collect(self):
        checked=datetime.now(timezone.utc).isoformat()
        try:
            with httpx.Client(base_url=self.base_url,timeout=self.timeout,transport=self.transport,follow_redirects=False) as client:
                listing=client.get('/containers/json')
                if listing.status_code!=200:return {'status':'error','checked_at':checked,'containers':[]}
                rows=[r for r in listing.json() if isinstance(r,dict) and r.get('Id')]
                def one(row):
                    try:
                        response=client.get(f"/containers/{row['Id']}/stats",params={'stream':'false'})
                        stats=response.json() if response.status_code==200 else {}
                    except (httpx.HTTPError,ValueError):
                        stats={}
                    names=[str(n).lstrip('/') for n in row.get('Names') or []]
                    return {'name':names[0] if names else row['Id'][:12],'state':str(row.get('State') or 'unknown'),
                        'cpu_percent':_cpu_percent(stats) if stats else None,'memory_bytes':_memory_bytes(stats) if stats else None}
                with ThreadPoolExecutor(max_workers=self.workers) as pool:
                    containers=list(pool.map(one,rows))
        except (httpx.HTTPError,ValueError,TypeError):
            return {'status':'unreachable','checked_at':checked,'containers':[]}
        return {'status':'available','checked_at':checked,'containers':containers}

    def refresh(self):
        try:result=self.collect()
        except Exception:result={'status':'error','containers':[]}
        with self.lock:
            self.cached,self.cached_at,self.refreshing=result,self.clock(),False

    def snapshot(self, wait=False):
        with self.lock:
            stale=self.cached_at is None or self.clock()-self.cached_at>=self.interval
            start=stale and not self.refreshing
            if start:self.refreshing=True
        if start:
            if wait:self.refresh()
            else:threading.Thread(target=self.refresh,daemon=True).start()
        with self.lock:
            return self.cached


SYSTEM_CONTAINERS=('coolify','coolify-proxy','coolify-db','coolify-redis','coolify-realtime','coolify-sentinel')


def attach_usage(coolify, docker):
    """Adds per-resource CPU/RAM by matching Coolify UUIDs inside container names."""
    if not isinstance(coolify,dict) or coolify.get('status')!='available':return coolify
    coolify=copy.deepcopy(coolify)
    containers=(docker or {}).get('containers') or []
    coolify['usage_status']=(docker or {}).get('status','unconfigured')
    used=set()
    for resource in coolify.get('resources') or []:
        uuid=resource.get('uuid')
        matched=[i for i,c in enumerate(containers) if uuid and uuid in c['name']]
        used.update(matched)
        cpu=[containers[i]['cpu_percent'] for i in matched if containers[i]['cpu_percent'] is not None]
        memory=[containers[i]['memory_bytes'] for i in matched if containers[i]['memory_bytes'] is not None]
        resource.update(containers=len(matched),cpu_percent=sum(cpu) if cpu else None,memory_bytes=sum(memory) if memory else None)
    system=[containers[i] for i in range(len(containers)) if i not in used and containers[i]['name'] in SYSTEM_CONTAINERS]
    coolify['system']=[{'name':c['name'],'state':c['state'],'cpu_percent':c['cpu_percent'],'memory_bytes':c['memory_bytes']} for c in system]
    for resource in coolify.get('resources') or []:resource.pop('uuid',None)
    return coolify


def overall(snapshot):
    """Worst-of summary; 'unknown' only when nothing beyond the container is measured."""
    level={'healthy':0,'warning':1,'critical':2}
    worst='healthy';reasons=[]
    def mark(state,reason):
        nonlocal worst
        if level[state]>level[worst]:worst=state
        reasons.append(reason)
    host=snapshot.get('host') or {}
    for key,name in (('cpu','VPS CPU'),('memory','VPS RAM'),('disk','VPS disk')):
        value=(host.get(key) or {}).get('usage_percent')
        if value is None:continue
        if value>=90:mark('critical',f'{name} {value:.0f}%')
        elif value>=80:mark('warning',f'{name} {value:.0f}%')
    coolify=snapshot.get('coolify') or {}
    if coolify.get('status') not in (None,'unconfigured','available'):mark('warning','Coolify API '+coolify['status'].replace('_',' '))
    for server in coolify.get('servers') or []:
        if server.get('reachable') is False:mark('critical',server['name']+' unreachable')
    summary=coolify.get('summary') or {}
    if summary.get('unhealthy'):mark('warning',f"{summary['unhealthy']} unhealthy container(s)")
    service=snapshot.get('service') or {}
    if service.get('database',{}).get('status')=='down':mark('critical','SignalFlex database unreachable')
    if service.get('runtime') in ('failed','stopped'):mark('critical','SignalFlex runtime '+service['runtime'])
    measured=host.get('status')=='available' or coolify.get('status')=='available'
    if worst=='healthy' and not measured:return {'status':'unknown','reasons':['Whole-VPS and Coolify monitoring are not configured']}
    return {'status':worst,'reasons':reasons}


def from_environment():
    proc=os.environ.get('HOST_PROC_PATH','').strip()
    disk=os.environ.get('HOST_DISK_PATH','').strip()
    url=os.environ.get('COOLIFY_API_URL','').strip()
    token=os.environ.get('COOLIFY_API_TOKEN','').strip()
    docker=os.environ.get('DOCKER_API_URL','').strip()
    return (HostSampler(proc,disk or None) if proc else None,
        CoolifyMonitor(url,token) if url and token else None,
        DockerStats(docker) if docker else None)
