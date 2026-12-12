"""Read-only application resource metrics; host/Coolify status only from explicit adapters."""
from datetime import datetime, timezone
from pathlib import Path
import os
import shutil
import threading
import time
from signalflex.host_health import attach_usage


class InfrastructureSampler:
    def __init__(self, cgroup_root='/sys/fs/cgroup', application_path='.', clock=time.monotonic, host=None, coolify=None, docker=None):
        self.host=host
        self.coolify=coolify
        self.docker=docker
        self.root=Path(cgroup_root)
        self.application_path=Path(application_path)
        self.clock=clock
        self.started=clock()
        self.previous=None
        self.lock=threading.Lock()

    def read(self, relative):
        return (self.root/relative).read_text(encoding='ascii').strip()

    def cpu_values(self):
        try:
            stat=dict(line.split() for line in self.read('cpu.stat').splitlines())
            used=int(stat['usage_usec'])/1_000_000
            quota,period=self.read('cpu.max').split()
            cores=int(quota)/int(period) if quota!='max' else None
        except (OSError,ValueError,KeyError):
            used=int(self.read('cpuacct/cpuacct.usage'))/1_000_000_000
            quota=int(self.read('cpu/cpu.cfs_quota_us'))
            period=int(self.read('cpu/cpu.cfs_period_us'))
            cores=quota/period if quota>0 else None
        if used<0 or (cores is not None and cores<=0):raise ValueError('Invalid CPU counters')
        return used,cores

    @staticmethod
    def visible_cpus():
        try:return len(os.sched_getaffinity(0)) or None
        except (AttributeError,OSError):return os.cpu_count()

    def memory_values(self):
        try:
            used=int(self.read('memory.current'));limit=self.read('memory.max')
            limit=None if limit=='max' else int(limit)
        except (OSError,ValueError):
            used=int(self.read('memory/memory.usage_in_bytes'))
            limit=int(self.read('memory/memory.limit_in_bytes'))
            if limit>=1<<60:limit=None
        if used<0 or (limit is not None and limit<=0):raise ValueError('Invalid memory counters')
        return used,limit

    def snapshot(self):
        result=self.local_snapshot()
        if self.coolify is not None:
            try:result['coolify']=self.coolify.snapshot()
            except Exception:result['coolify']={'status':'error'}
            if self.docker is not None:
                try:result['coolify']=attach_usage(result['coolify'],self.docker.snapshot())
                except Exception:pass
        return result

    def local_snapshot(self):
        with self.lock:
            now=self.clock()
            result={'sampled_at':datetime.now(timezone.utc).isoformat(),'scope':'container',
                'cpu':{'usage_percent':None,'limit_cores':None,'status':'unavailable'},
                'memory':{'used_bytes':None,'limit_bytes':None,'usage_percent':None,'status':'unavailable','scope':'cgroup'},
                'disk':{'total_bytes':None,'used_bytes':None,'free_bytes':None,'usage_percent':None,'status':'unavailable','path_scope':'application_filesystem','shared_filesystem_possible':True},
                'process':{'uptime_seconds':max(0,now-self.started),'scope':'application_monitor','status':'available'},
                'restarts':{'count':None,'status':'unavailable'},
                'host':{'status':'unconfigured'},'coolify':{'status':'unconfigured'}}
            try:
                used,cores=self.cpu_values()
                cpu=result['cpu'];cpu['limit_cores']=cores
                # Without a quota the container may use every visible CPU, so measure against those.
                capacity=cores if cores is not None else self.visible_cpus()
                cpu.update(capacity_cores=capacity,basis='limit' if cores is not None else 'visible_cpus')
                cpu['status']='warming_up'
                if self.previous is not None:
                    before,old_used=self.previous
                    elapsed=now-before
                    if 0<elapsed<=120 and used>=old_used and capacity:
                        cpu['usage_percent']=max(0,min(100,(used-old_used)/elapsed/capacity*100))
                        cpu['status']='available'
                    elif elapsed>120:cpu['status']='stale'
                    elif not capacity:cpu['status']='unavailable'
                self.previous=(now,used)
            except (OSError,ValueError,KeyError,ZeroDivisionError):
                self.previous=None
            try:
                used,limit=self.memory_values()
                result['memory'].update(used_bytes=used,limit_bytes=limit,usage_percent=used/limit*100 if limit else None,status='available')
            except (OSError,ValueError,ZeroDivisionError):pass
            try:
                disk=shutil.disk_usage(self.application_path)
                if disk.total<=0:raise ValueError('Invalid filesystem size')
                result['disk'].update(total_bytes=disk.total,used_bytes=disk.used,free_bytes=disk.free,usage_percent=disk.used/disk.total*100,status='available')
            except (OSError,ValueError):pass
            # Linux process age, not host uptime. No PID or host uptime is exposed.
            try:
                stat=Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()
                started_ticks=int(stat[19])
                boot_age=float(Path('/proc/uptime').read_text().split()[0])
                result['process'].update(uptime_seconds=max(0,boot_age-started_ticks/os.sysconf('SC_CLK_TCK')),scope='application_process')
            except (OSError,ValueError,IndexError,AttributeError):pass
            if self.host is not None:
                try:result['host']=self.host.snapshot()
                except Exception:result['host']={'status':'unavailable'}
            return result
