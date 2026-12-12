import {Feedback} from './Feedback.jsx';
import React,{useEffect,useState}from'react';import{request}from'./api.js';import Modal from'./Modal.jsx';

// Owner-only Delivery queue cleanup. The server deletes only finished items
// older than the chosen age and always keeps pending, sending and uncertain work.
const kinds=[
 ['delivered','Sent','Delivered messages. They stay in Telegram; only the record here is removed.'],
 ['failed','Failed or incomplete','Items that could not be sent. They can no longer be retried after this.'],
 ['skipped','Skipped','Items the system chose not to send.'],
];
const ages=[0,1,7,30];const WORD='CLEAR';
export default function QueueCleanup({token,onClose,onCleared}){
 const[days,D]=useState(0),[data,S]=useState(null),[chosen,C]=useState(()=>new Set(['delivered','failed','skipped'])),[typed,T]=useState(''),[busy,B]=useState(false),[error,E]=useState('');
 useEffect(()=>{S(null);request(token,'deliveries/cleanup-summary?older_than_days='+days).then(S).catch(e=>E(e.message))},[token,days]);
 function toggle(key){const next=new Set(chosen);next.has(key)?next.delete(key):next.add(key);C(next)}
 const ok=chosen.size&&typed.trim().toUpperCase()===WORD;
 async function submit(e){e.preventDefault();if(busy||!ok)return;B(true);E('');
  try{const r=await request(token,'deliveries/cleanup','POST',{kinds:[...chosen],older_than_days:days});onCleared?.(r.removed+' queue items deleted permanently.')}catch(e){E(e.message)}finally{B(false)}}
 const kept=data?.kept;
 return <Modal title="Clean up delivery queue" busy={busy} onClose={onClose}><form onSubmit={submit}>
  <p>Deletes finished queue items and their message records for good. Messages already posted in Telegram are not touched.</p>
  <label>Older than<select value={days} disabled={busy} onChange={e=>D(+e.target.value)}>{ages.map(n=><option key={n} value={n}>{n===0?'All, including today':n===1?'1 day':n+' days'}</option>)}</select></label>
  <div className="resource-picker">{kinds.map(([key,name,note])=><label className="checkbox-label" key={key}><input type="checkbox" disabled={busy} checked={chosen.has(key)} onChange={()=>toggle(key)}/><span style={{display:"grid",gap:2}}><span><strong>{name}</strong>{data&&<> · {data.removable[key]} items</>}</span><small style={{marginLeft:0}}>{note}</small></span></label>)}</div>
  {kept&&<p className="subtle">Always kept: {kept.in_flight} waiting or sending{kept.stuck?' ('+kept.stuck+' stuck for over '+data.stuck_minutes+' min)':''} · {kept.uncertain} uncertain · {days===0?'anything newer than 10 minutes':'everything from the last 24 hours'}. Use Retry or Reconcile for those.</p>}
  <label>Type <strong>{WORD}</strong> to confirm<input required disabled={busy} value={typed} onChange={e=>T(e.target.value)} autoComplete="off"/></label>
  {error&&<Feedback error>{error}</Feedback>}
  <div className="modal-footer"><button type="button" disabled={busy} onClick={onClose}>Cancel</button><button className="danger" disabled={busy||!ok}>{busy?'Cleaning…':'Delete permanently'}</button></div>
 </form></Modal>
}
