import {Feedback} from './Feedback.jsx';
import React,{useEffect,useState}from'react';import{request}from'./api.js';import Modal from'./Modal.jsx';

// Owner-only manual Clear history. The server deletes the chosen rows for good
// and always keeps in-flight work (pending/sending/uncertain, open alerts, AI inputs under review).
const kinds=[
 ['activity','Activity log','Recent activity and System audit entries.'],
 ['messages','Message history','Finished messages older than 24 hours, with their delivery and edit records. The last 24 hours and anything still sending or uncertain stay, so nothing is ever sent twice.'],
 ['ai','AI review history','Delivered, rejected and failed AI inputs. Inputs waiting for review stay.'],
 ['ai_costs','AI call and cost log','Clears call diagnostics. Token and cost totals remain available.'],
 ['alerts','Resolved alerts','Open alerts stay.'],
 ['recovery','Recovery history','Finished recovery scan records. Checkpoints stay.'],
 ['ai_inputs','AI stored inputs and images','Saved text and images of finished AI jobs. Signal results stay, but these jobs can no longer be replayed.'],
 ['ai_events','AI connection log','Connection test and switch events. Saved connections and keys stay.'],
 ['temp_files','Leftover temp files','Media and image files left on the server after a crash or restart. Files in use stay.'],
];
const WORD='CLEAR';
export default function ClearHistory({token,onClose,onCleared,initial=['activity']}){
 const[counts,C]=useState(null),[chosen,S]=useState(()=>new Set(initial)),[typed,T]=useState(''),[busy,B]=useState(false),[error,E]=useState('');
 useEffect(()=>{request(token,'history/summary').then(C).catch(e=>E(e.message))},[token]);
 function toggle(key){const next=new Set(chosen);next.has(key)?next.delete(key):next.add(key);S(next)}
 async function submit(e){e.preventDefault();if(busy||!chosen.size||typed.trim().toUpperCase()!==WORD)return;B(true);E('');
  try{const body=Object.fromEntries(kinds.map(([key])=>[key,chosen.has(key)]));const result=await request(token,'history/clear','POST',body);
   const total=Object.values(result.removed).reduce((a,b)=>a+b,0);onCleared?.(total+' records deleted permanently.')}catch(e){E(e.message)}finally{B(false)}}
 return <Modal title="Clear history" busy={busy} onClose={onClose}><form onSubmit={submit}>
  <p>Choose what to delete. It is removed from the database for good and cannot be undone. Settings, accounts, sources and messages already posted in Telegram are not touched.</p>
  <div className="resource-picker">{kinds.map(([key,name,note])=><label className="checkbox-label" key={key}><input type="checkbox" disabled={busy} checked={chosen.has(key)} onChange={()=>toggle(key)}/><span style={{display:"grid",gap:2}}><span><strong>{name}</strong>{counts&&<> · {counts[key]} records</>}</span><small style={{marginLeft:0}}>{note}</small></span></label>)}</div>
  <label>Type <strong>{WORD}</strong> to confirm<input required disabled={busy} value={typed} onChange={e=>T(e.target.value)} autoComplete="off"/></label>
  {error&&<Feedback error>{error}</Feedback>}
  <div className="modal-footer"><button type="button" disabled={busy} onClick={onClose}>Cancel</button><button className="danger" disabled={busy||!chosen.size||typed.trim().toUpperCase()!==WORD}>{busy?'Clearing…':'Delete permanently'}</button></div>
 </form></Modal>
}
