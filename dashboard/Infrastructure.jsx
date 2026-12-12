import {fmtPct as pct,fmtRate as rate,fmtMem as mb} from './infrastructure-format.mjs';
import {PageMeta} from './WorkspaceKit.jsx';
import {Skeleton} from './Feedback.jsx';
import React,{useEffect,useRef,useState}from'react';
import{request,time,label}from'./api.js';
import InfraHistory from'./InfraHistory.jsx';

const POLL_MS=5000,HISTORY=60;
const gb=v=>Number.isFinite(v)?(v/1e9).toFixed(v>=1e11?0:1)+' GB':'—';
const sum=(rows,key)=>{const v=rows.map(r=>r[key]).filter(Number.isFinite);return v.length?v.reduce((a,b)=>a+b,0):null};
const tone=v=>!Number.isFinite(v)?'muted':v>=90?'failed':v>=80?'uncertain':'delivered';
const statusTone={healthy:'delivered',warning:'uncertain',critical:'failed',unknown:'muted'};
function duration(s){if(!Number.isFinite(s))return'—';const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);return d?`${d}d ${h}h`:h?`${h}h ${m}m`:`${m}m`}

function Spark({points}){
 const values=points.filter(Number.isFinite);
 if(values.length<2)return <svg className="infra-spark" viewBox="0 0 100 28" aria-hidden="true"/>;
 const step=100/(HISTORY-1),offset=(HISTORY-points.length)*step;
 const d=points.map((v,i)=>Number.isFinite(v)?`${offset+i*step},${(28-v/100*26-1).toFixed(1)}`:null).filter(Boolean).join(' ');
 return <svg className="infra-spark" viewBox="0 0 100 28" preserveAspectRatio="none" aria-hidden="true"><polyline points={d} fill="none" stroke="currentColor" strokeWidth="1.6" vectorEffect="non-scaling-stroke"/></svg>;
}

function Gauge({title,value,note,history}){
 return <article className="metric infra-metric"><div className="metric-top"><span>{title}</span><span className={'status-dot '+tone(value)}/></div><strong>{pct(value)}</strong><div className={'infra-bar '+tone(value)}><div style={{width:Number.isFinite(value)?Math.min(100,value)+'%':'0%'}}/></div>{history&&<Spark points={history}/>}<small>{note}</small></article>;
}

function Stat({title,value,note,text}){
 return <article className={'metric infra-metric'+(text?' infra-text':'')}><div className="metric-top"><span>{title}</span></div><strong>{value}</strong><small>{note}</small></article>;
}

export default function Infrastructure({token,principal}){
 const[data,S]=useState(null),[error,E]=useState(''),[loading,L]=useState(true);
 const[lastOk,O]=useState(null),[now,N]=useState(Date.now()),[history,H]=useState({cpu:[],ram:[]});
 const allowed=['owner','manager'].includes(principal?.role);
 const timer=useRef(null);
 useEffect(()=>{if(!allowed)return;let active=true,inflight=false;const controller=new AbortController();
  async function load(){if(inflight||document.hidden)return;inflight=true;try{const value=await request(token,'infrastructure','GET',undefined,controller.signal);if(!active)return;S(value);E('');O(Date.now());
   const host=value?.host?.status==='available'?value.host:null;
   const cpu=host?host.cpu?.usage_percent:value?.cpu?.usage_percent,ram=host?host.memory?.usage_percent:value?.memory?.usage_percent;
   H(h=>({cpu:[...h.cpu,cpu??null].slice(-HISTORY),ram:[...h.ram,ram??null].slice(-HISTORY)}))}
   catch(e){if(active&&e.name!=='AbortError')E(e.message)}finally{inflight=false;if(active)L(false)}}
  const visible=()=>{if(!document.hidden)load()};
  L(true);load();timer.current=setInterval(load,POLL_MS);document.addEventListener('visibilitychange',visible);
  return()=>{active=false;controller.abort();clearInterval(timer.current);document.removeEventListener('visibilitychange',visible)}},[token,allowed]);
 useEffect(()=>{const t=setInterval(()=>N(Date.now()),1000);return()=>clearInterval(t)},[]);
 if(!allowed)return <p>Infrastructure metrics require owner or authorized manager access.</p>;
 const host=data?.host,coolify=data?.coolify,service=data?.service,overall=data?.overall;
 const hostOn=host?.status==='available',coolifyOn=coolify?.status==='available',usageOn=coolifyOn&&coolify.usage_status==='available';
 const groups=coolifyOn?Object.entries(coolify.resources.reduce((g,r)=>{(g[r.project??'Other']??=[]).push(r);return g},{})):[];
 const age=lastOk?Math.max(0,Math.round((now-lastOk)/1000)):null,stale=age!=null&&age>POLL_MS/1000*4;
 const liveText=error&&!data?'Offline':stale?`Stale · ${age}s ago`:age==null?'Connecting…':`Live · updated ${age}s ago`;
 const st=overall?.status??'unknown';
 return <section aria-busy={loading} className="infra">
  <PageMeta>Dhaka time · Refreshes every {POLL_MS/1000} s</PageMeta><div className="section-heading"><h2>Server status</h2>
   <div className="infra-actions"><span className={'pill '+(stale||error?'warning':'success')}><span className={'status-dot '+(stale||error?'uncertain':'delivered')+' infra-pulse'}/>{liveText}</span></div></div>
  {error&&<p className="error" role="alert">Latest refresh failed: {error}{data?' · showing last good values':''}</p>}
  {loading&&!data?<Skeleton>Reading current status…</Skeleton>:<>
  <div className={'context-banner infra-overall '+statusTone[st]}><span className={'status-dot '+statusTone[st]}/><div><strong>Overall: {label(st)}</strong><p>{overall?.reasons?.length?overall.reasons.join(' · '):st==='healthy'?'All measured checks are within limits.':'—'}</p></div></div>

  <h3 className="infra-title">Connections</h3>
  <div className="infra-conns">{[
   ['VPS metrics',host?.status,{available:'Reading CPU, RAM, disk and network from the host',unconfigured:'Host /proc mount not set',unavailable:'Host files could not be read'}],
   ['Coolify API',coolify?.status,{available:`${coolify?.summary?.total??0} apps found · checked ${coolify?.checked_at?time(coolify.checked_at):'—'}`,unconfigured:'API URL or token not set',unauthorized:'Token was rejected',unreachable:'Panel did not answer',error:'Panel returned an error'}],
   ['Docker stats proxy',coolifyOn?coolify.usage_status:'unconfigured',{available:'Per-app CPU and RAM are live',unconfigured:'DOCKER_API_URL not set',unreachable:'Proxy did not answer',warming_up:'First reading in progress'}],
   ['Database',service?.database?.status==='up'?'available':service?'down':undefined,{available:`Answering in ${service?.database?.latency_ms??'—'} ms`,down:'No answer within 3s'}],
  ].map(([name,st,notes])=>{const ok=st==='available',wait=st==='warming_up'||st==null;return <div className="infra-conn" key={name}><span className={'status-dot '+(ok?'delivered':wait?'uncertain':st==='unconfigured'?'muted':'failed')}/><div><strong>{name}</strong><span className={'pill '+(ok?'success':wait?'':'failed')}>{ok?'Connected':wait?'Checking…':label(st)}</span><small>{notes[st]??''}</small></div></div>})}</div>

  <h3 className="infra-title">Main VPS</h3>
  {hostOn?<div className="cards">
   <Gauge title="CPU" value={host.cpu?.usage_percent} history={history.cpu} note={host.cpu?.status==='warming_up'?'Waiting for a second sample':`${host.cpu?.cores??'?'} cores · load ${host.load?host.load['1m'].toFixed(2)+' / '+host.load['5m'].toFixed(2)+' / '+host.load['15m'].toFixed(2):'—'}`}/>
   <Gauge title="RAM" value={host.memory?.usage_percent} history={history.ram} note={`${gb(host.memory?.used_bytes)} used of ${gb(host.memory?.total_bytes)}${host.swap?.status==='available'?' · swap '+pct(host.swap.usage_percent):''}`}/>
   <Gauge title="Disk" value={host.disk?.usage_percent} note={host.disk?.status==='available'?`${gb(host.disk.free_bytes)} free of ${gb(host.disk.total_bytes)}`:'Host disk path not configured'}/>
   <Stat title="CPU waiting" value={pct(host.cpu?.iowait_percent)} note={`Waiting on disk (iowait) · steal ${pct(host.cpu?.steal_percent)} taken by the provider`}/>
   <Stat title="Network" value={rate(host.network?.rx_bps)} note={host.network?.status==='available'?`In · out ${rate(host.network.tx_bps)}`:'Host network file not mounted'}/>
   <Stat title="Uptime" value={duration(host.uptime_seconds)} note="Since last VPS reboot"/>
  </div>:<p className="subtle infra-off">Whole-VPS metrics are {label(host?.status??'unconfigured')}. Set <code>HOST_PROC_PATH</code> (read-only host /proc mount) to enable them.</p>}

  {hostOn&&<InfraHistory token={token} cores={host.cpu?.cores}/>}

  <h3 className="infra-title">Projects and apps on this VPS</h3>
  {coolifyOn?<>
   <div className="infra-chips"><span className="pill">{coolify.summary.projects??'—'} projects</span><span className="pill">{coolify.summary.running}/{coolify.summary.total} running</span>{coolify.summary.unhealthy>0&&<span className="pill warning">{coolify.summary.unhealthy} unhealthy</span>}{coolify.summary.stopped>0&&<span className="pill">{coolify.summary.stopped} stopped</span>}{(coolify.servers??[]).map(s=><span key={s.name} className={'pill '+(s.reachable===false?'failed':'success')}>{s.name}: {s.reachable===false?'unreachable':'reachable'}</span>)}{coolify.version&&<span className="pill infra-raw">Coolify {coolify.version}</span>}</div>
   {usageOn?null:<p className="subtle infra-off">Per-app CPU and RAM: {label(coolify.usage_status??'unconfigured')}{(coolify.usage_status??'unconfigured')==='unconfigured'?<>. Set <code>DOCKER_API_URL</code> to a read-only Docker stats proxy to enable it.</>:''}</p>}
   {groups.map(([project,items])=><div className="infra-group" key={project}><div className="infra-group-head"><strong>{project}</strong><small>{items.filter(r=>r.state==='running').length}/{items.length} running{usageOn?` · CPU ${pct(sum(items,'cpu_percent'))} · RAM ${mb(sum(items,'memory_bytes'))}`:''}</small></div>
    <div className="infra-list" role="list">{items.map((r,i)=>{const bad=r.health==='unhealthy'||['degraded','restarting'].includes(r.state),off=['exited','stopped'].includes(r.state);return <div role="listitem" className={'infra-row'+(usageOn?' with-usage':'')} key={r.name+i}><span className={'status-dot '+(bad?'failed':off?'muted':r.state==='running'?'delivered':'uncertain')}/><span className="infra-name">{r.url?<a href={r.url} target="_blank" rel="noreferrer noopener">{r.name}</a>:r.name}<small>{label(r.type)}{r.environment&&r.environment!=='production'?' · '+r.environment:''}</small></span>{usageOn&&<span className="infra-usage">{pct(r.cpu_percent)}<small>CPU</small></span>}{usageOn&&<span className="infra-usage">{mb(r.memory_bytes)}<small>RAM</small></span>}<span className={'pill '+(bad?'failed':off?'':'success')}>{label(r.state)}{r.health!=='unknown'?' · '+r.health:''}</span></div>})}</div></div>)}
   {usageOn&&coolify.system?.length>0&&<div className="infra-group"><div className="infra-group-head"><strong>Coolify system</strong><small>CPU {pct(sum(coolify.system,'cpu_percent'))} · RAM {mb(sum(coolify.system,'memory_bytes'))}</small></div><div className="infra-list" role="list">{coolify.system.map(c=><div role="listitem" className="infra-row with-usage" key={c.name}><span className={'status-dot '+(c.state==='running'?'delivered':'muted')}/><span className="infra-name">{c.name}</span><span className="infra-usage">{pct(c.cpu_percent)}<small>CPU</small></span><span className="infra-usage">{mb(c.memory_bytes)}<small>RAM</small></span><span className={'pill '+(c.state==='running'?'success':'')}>{label(c.state)}</span></div>)}</div></div>}
  </>:<p className="subtle infra-off">Coolify status is {label(coolify?.status??'unconfigured')}.{(coolify?.status??'unconfigured')==='unconfigured'?<> Set <code>COOLIFY_API_URL</code> and a read-only <code>COOLIFY_API_TOKEN</code> to enable it.</>:''}</p>}

  <h3 className="infra-title">SignalFlex service</h3>
  <div className="cards">
   <Stat text title="Runtime" value={{configuration_ready:'Ready',running:'Running'}[service?.runtime]??label(service?.runtime??'unknown')} note={(service?.runtime==='configuration_ready'?'Configured, forwarding not running · ':'')+(service?.worker_ready?'Worker owns the runtime lock':'Worker not ready')}/>
   <Stat title="Database" value={service?.database?.status==='up'?service.database.latency_ms+' ms':'Down'} note={service?.database?.status==='up'?'Round-trip query latency':'Database did not answer within 3s'}/>
   <Gauge title="App container CPU" value={data?.cpu?.usage_percent} note={data?.cpu?.status==='warming_up'?'Waiting for a second sample':data?.cpu?.limit_cores?`Limit ${data.cpu.limit_cores} cores`:`Share of ${data?.cpu?.capacity_cores??'?'} VPS cores · no limit set`}/>
   <Stat title="App container RAM" value={gb(data?.memory?.used_bytes)} note={`Limit ${data?.memory?.limit_bytes?gb(data.memory.limit_bytes):'none'} · app uptime ${duration(data?.process?.uptime_seconds)}`}/>
  </div>
  <p className="subtle">Last measured {data?.sampled_at?time(data.sampled_at):'unknown'}{coolify?.checked_at?' · Coolify checked '+time(coolify.checked_at):''} · GB uses decimal bytes. Updates pause while this tab is hidden.</p>
  </>}
 </section>;
}
