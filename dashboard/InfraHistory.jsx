import {fmtPct,fmtRate,fmtMem} from './infrastructure-format.mjs';
import {Skeleton} from './Feedback.jsx';
import React,{useEffect,useRef,useState}from'react';
import{request}from'./api.js';

const RANGES=[['1h','1 hour'],['6h','6 hours'],['24h','24 hours'],['7d','7 days'],['30d','30 days']];
const H=160,PAD={l:40,r:12,t:10,b:22};
const BLUE='var(--series-1)',ORANGE='var(--series-2)';
const fmtLoad=v=>Number.isFinite(v)?v.toFixed(2):'—';
function stamp(t,range){const d=new Date(t);const o=range==='7d'||range==='30d'?{day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit'}:{hour:'2-digit',minute:'2-digit'};return d.toLocaleString('en-GB',{timeZone:'Asia/Dhaka',...o})}
function niceMax(v){if(!(v>0))return 1;const p=10**Math.floor(Math.log10(v)),n=v/p;return(n<=1?1:n<=2?2:n<=5?5:10)*p}

function Chart({title,points,series,range,max,fixedMax,format,reference,extra}){
 const[hover,V]=useState(null),[W,setW]=useState(600),box=useRef(null);
 useEffect(()=>{const el=box.current;if(!el||typeof ResizeObserver==='undefined')return;const o=new ResizeObserver(([e])=>{const w=Math.round(e.contentRect.width);if(w>0)setW(w)});o.observe(el);return()=>o.disconnect()},[points.length>1]);
 const n=points.length,iw=W-PAD.l-PAD.r,ih=H-PAD.t-PAD.b;
 const values=points.flatMap(p=>series.map(s=>p[s.key])).filter(Number.isFinite);
 const top=fixedMax??niceMax(Math.max(max??0,reference?.value??0,...values,0)*1.1);
 const x=i=>PAD.l+(n<2?iw/2:i/(n-1)*iw),y=v=>PAD.t+ih-Math.min(1,Math.max(0,v/top))*ih;
 const path=key=>{let d='',pen=false;points.forEach((p,i)=>{const v=p[key];if(!Number.isFinite(v)){pen=false;return}d+=(pen?'L':'M')+x(i).toFixed(1)+' '+y(v).toFixed(1);pen=true});return d};
 const last=s=>{for(let i=n-1;i>=0;i--)if(Number.isFinite(points[i][s.key]))return i;return-1};
 function move(e){const r=e.currentTarget.getBoundingClientRect();const px=(e.clientX-r.left)/r.width*W;V(n?Math.max(0,Math.min(n-1,Math.round((px-PAD.l)/iw*(n-1)))):null)}
 const ticks=[0,top/2,top],h=hover!=null?points[hover]:null;
 const label=[0,Math.floor((n-1)/2),n-1].filter((v,i,a)=>n>1&&a.indexOf(v)===i);
 return <article className="infra-chart">
  <div className="infra-chart-head"><strong>{title}</strong>{series.length>1&&<span className="infra-legend">{series.map(s=><span key={s.key}><i style={{background:s.color}}/>{s.name}</span>)}</span>}</div>
  {n<2?<p className="subtle infra-chart-empty">Collecting data… history fills in one point per minute.</p>:
  <div ref={box} className="infra-chart-plot" onMouseMove={move} onMouseLeave={()=>V(null)}>
   <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={title+' over the last '+range}>
    {ticks.map(t=><g key={t}><line x1={PAD.l} x2={W-PAD.r} y1={y(t)} y2={y(t)} className="infra-grid"/><text x={PAD.l-6} y={y(t)+4} textAnchor="end" className="infra-axis">{format(t,true)}</text></g>)}
    {label.map(i=><text key={i} x={x(i)} y={H-6} textAnchor={i===0?'start':i===n-1?'end':'middle'} className="infra-axis">{stamp(points[i].t,range)}</text>)}
    {reference&&reference.value<=top&&<g><line x1={PAD.l} x2={W-PAD.r} y1={y(reference.value)} y2={y(reference.value)} className="infra-ref"/><text x={W-PAD.r} y={y(reference.value)-4} textAnchor="end" className="infra-axis">{reference.label}</text></g>}
    {series.map(s=><path key={s.key} d={path(s.key)} fill="none" stroke={s.color} strokeWidth="2" strokeLinejoin="round" vectorEffect="non-scaling-stroke"/>)}
    {series.length>1&&series.map(s=>{const i=last(s);return i<0?null:<text key={s.key} x={x(i)-4} y={y(points[i][s.key])-6} textAnchor="end" className="infra-axis infra-direct">{s.name}</text>})}
    {h&&<g><line x1={x(hover)} x2={x(hover)} y1={PAD.t} y2={PAD.t+ih} className="infra-cross"/>{series.map(s=>Number.isFinite(h[s.key])&&<circle key={s.key} cx={x(hover)} cy={y(h[s.key])} r="4" fill={s.color} className="infra-dot"/>)}</g>}
   </svg>
   {h&&<div className="infra-tip" style={{left:Math.min(70,Math.max(0,x(hover)/W*100-10))+'%'}}><strong>{stamp(h.t,'7d')}</strong>{series.map(s=><span key={s.key}><i style={{background:s.color}}/>{s.name}: {format(h[s.key])}</span>)}{extra?.(h)}</div>}
  </div>}
 </article>;
}

export default function InfraHistory({token,cores}){
 const[range,setRange]=useState(()=>{try{return localStorage.getItem('infraRange')||'24h'}catch{return'24h'}});
 const[data,S]=useState(null),[error,E]=useState('');
 useEffect(()=>{let active=true;const controller=new AbortController();
  async function load(){if(document.hidden)return;try{const v=await request(token,'infrastructure/history?range='+range,'GET',undefined,controller.signal);if(active){S(v);E('')}}catch(e){if(active&&e.name!=='AbortError')E(e.message)}}
  S(null);load();const t=setInterval(load,60000);
  return()=>{active=false;controller.abort();clearInterval(t)}},[token,range]);
 function pick(r){setRange(r);try{localStorage.setItem('infraRange',r)}catch{}}
 const points=data?.points??[];
 return <section className="infra-history">
  <div className="infra-history-head"><h3 className="infra-title">History</h3>
   <div className="infra-range" role="group" aria-label="Time range">{RANGES.map(([k,l])=><button key={k} className={k===range?'active':''} aria-pressed={k===range} onClick={()=>pick(k)} title={l}>{k}</button>)}</div></div>
  {error&&<p className="error" role="alert">History could not load: {error}</p>}
  {!data&&!error?<Skeleton>Loading history…</Skeleton>:data&&<>
   <div className="infra-charts">
    <Chart title="VPS CPU" points={points} range={range} fixedMax={100} format={(v,a)=>a?v+'%':fmtPct(v)} series={[{key:'cpu',name:'CPU',color:BLUE}]}
     extra={p=><><span>Peak: {fmtPct(p.cpu_peak)}</span><span>Waiting on disk (iowait): {fmtPct(p.iowait)}</span><span>Taken by host (steal): {fmtPct(p.steal)}</span><span>SignalFlex app: {fmtPct(p.app_cpu)}</span></>}/>
    <Chart title="Load average (1 min)" points={points} range={range} max={cores} format={fmtLoad} reference={cores?{value:cores,label:cores+' cores'}:null} series={[{key:'load',name:'Load',color:BLUE}]}/>
    <Chart title="VPS RAM" points={points} range={range} fixedMax={100} format={(v,a)=>a?v+'%':fmtPct(v)} series={[{key:'memory',name:'RAM',color:BLUE}]}/>
    <Chart title="VPS disk" points={points} range={range} fixedMax={100} format={(v,a)=>a?v+'%':fmtPct(v)} series={[{key:'disk',name:'Disk',color:BLUE}]}/>
    <Chart title="Network" points={points} range={range} format={(v,a)=>a?(v*8>=1e6?+(v*8/1e6).toFixed(1)+'M':Math.round(v*8/1e3)+'k'):fmtRate(v)} series={[{key:'rx',name:'In',color:BLUE},{key:'tx',name:'Out',color:ORANGE}]}/>
   </div>
   <h3 className="infra-title">Heaviest apps in this range</h3>
   {data.top?.length?<div className="table-wrap"><table className="infra-top"><thead><tr><th>App</th><th>Project</th><th>Avg CPU</th><th>Peak CPU</th><th>Avg RAM</th></tr></thead>
    <tbody>{data.top.map(r=><tr key={r.name}><td>{r.name}</td><td>{r.project??'—'}</td><td>{fmtPct(r.cpu_avg)}</td><td>{fmtPct(r.cpu_peak)}</td><td>{fmtMem(r.memory_avg)}</td></tr>)}</tbody></table></div>
    :<p className="subtle">No per-app samples in this range yet.</p>}
   <p className="subtle">{data.samples} one-minute samples · each point averages {Math.round(data.bucket_seconds/60)} min · CPU % is of all VPS cores · kept 30 days.</p>
  </>}
 </section>;
}
