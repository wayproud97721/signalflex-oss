import {PageAction} from './WorkspaceKit.jsx';import More from './More.jsx';import './ai-studio.css';
import {Feedback, Skeleton} from './Feedback.jsx';
import React,{useEffect,useState} from 'react';import{request,time,label}from './api.js';import Icon from './Icons.jsx';import Modal from './Modal.jsx';import Connections from './AIConnections.jsx';import ClearHistory from './ClearHistory.jsx';

const loadExamples = () => import('./AIExamples.jsx');
const Examples = React.lazy(loadExamples);
const ExampleActions = React.lazy(() => loadExamples().then(m => ({default: m.ExampleActions})));

// Owner-only AI replica engine: settings, authorized inputs, review queue and history.
const statusTone={queued:'neutral',processing:'neutral',needs_review:'warning',approved:'neutral',sending:'neutral',delivered:'success',uncertain:'danger',rejected:'neutral',failed:'danger'};
const statusText={needs_review:'Needs review'};
const seconds=v=>v==null?'Not measured':Number(v).toFixed(2)+'s';
function blobUrl(token,path){return fetch('/api/'+path,{credentials:'same-origin',cache:'no-store',headers:token&&token!=='access'?{Authorization:'Bearer '+token}:{}}).then(r=>{if(!r.ok)throw new Error('Image unavailable');return r.blob()}).then(b=>URL.createObjectURL(b))}
function readFile(file){return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result));reader.onerror=()=>reject(new Error('The image could not be read'));reader.readAsDataURL(file)})}

export default function AI({token,initialTab}){
 const[tab,T]=useState(initialTab==='format'?'settings':['examples','usage','new','connections','settings','cleanup','sources'].includes(initialTab)?initialTab:'queue'),[status,S]=useState(null),[error,E]=useState(''),[version,V]=useState(0);
 useEffect(()=>{let active=true;request(token,'ai/settings').then(v=>{if(active){S(v);E('')}}).catch(e=>{if(active)E(e.message)});return()=>{active=false}},[token,version]);
 const refresh=()=>V(v=>v+1);
 const paused=status?.state?.paused_until&&new Date(status.state.paused_until)>new Date();
 return <div className="ai-studio">
  {error&&<Feedback error>{error}</Feedback>}
  {status&&<div className="ai-status-row"><span className={'pill '+(status.enabled?(paused?'warning':'success'):'neutral')}><span className={'status-dot '+(status.enabled&&!paused?'delivered':'muted')}/>{!status.enabled?'AI off':paused?(status.state.pause_reason==='quota'?'Paused: rate limit or quota':'Paused: connection problem'):'AI on'}</span><span className={'pill '+(status.connection?.status==='ok'?'success':status.connection?.status==='untested'||!status.connection?'neutral':'warning')} style={{textTransform:'none'}}>{status.connection?status.connection.name+' · '+status.connection.model:'No AI connection'}</span><span className="pill">{status.jobs?.needs_review??0} to review</span><span className="pill">{status.jobs?.queued??0} queued</span>{!status.destination_ready&&<span className="pill warning">Delivery bot destination not verified</span>}</div>}
  {paused&&status.state.pause_reason==='quota' &&<p className="notice" role="status">The selected AI route hit its rate limit or quota ({status.state.quota_scope}). Queued inputs wait and resume automatically after {time(status.state.paused_until)} (Dhaka). Regular forwarding is not affected.</p>}
  {paused&&status.state.pause_reason==='api_key'&&<p className="error" role="alert">The AI connection was refused: {status.state.last_error} Fix or replace it under Connections to resume; saving a connection resumes queued work.</p>}
  <div className="ai-view-tabs" role="tablist" aria-label="AI sections">{[['queue','Review & history'],['sources','Restricted channels'],['new','Add input'],['connections','Connections'],['settings','Format'],['examples','Examples'],['usage','Usage'],['cleanup','Cleanup']].map(([id,name])=><button key={id} role="tab" aria-selected={tab===id} onClick={()=>T(id)}>{name}</button>)}</div>
  {tab==='queue'&&<Queue token={token} onChange={refresh} onAdd={()=>T('new')}/>}
  {tab==='examples'&&<React.Suspense fallback={<Skeleton>Loading examples…</Skeleton>}><Examples token={token} onReview={()=>T("queue")}/></React.Suspense>}
  {tab==='sources'&&<Sources token={token} status={status}/>}
  {tab==='new'&&<NewInput token={token} onCreated={()=>{refresh();T('queue')}}/>}
  {tab==='connections'&&<Connections token={token} onChange={refresh}/>}
  {tab==='usage'&&<Connections token={token} onChange={refresh} usageOnly>
  <details className="ai-fold"><summary>How AI works, connections and timing</summary><p>Processing uses free OpenRouter models only. Direct delivery runs independently. AI processes authorized inputs and enabled source posts. Review the original content alongside the analysis.</p>
  {status&&status.connections?.length>0&&<div className="ai-chain" role="list" aria-label="AI connections in use" style={{display:'flex',flexWrap:'wrap',gap:8,alignItems:'center',margin:'4px 0 12px'}}>{status.connections.map((c,i)=>{const on=c.role!=='off'&&status.enabled;const ok=c.status==='ok';const tone=!on?'neutral':ok?'success':c.status==='untested'?'neutral':'warning';return <span role="listitem" key={c.id} className={'pill '+tone} style={{textTransform:'none',gap:6,display:'inline-flex',alignItems:'center'}} title={c.model}>{i>0&&c.role!=='off'&&<span aria-hidden="true">→</span>}<span className={'status-dot '+(on&&ok?'delivered':'muted')}/><b>{c.role==='primary'?'1st':c.role==='fallback'?'Then':'Off'}</b> {c.name} · {c.model} · {!status.enabled?'AI off':c.role==='off'?'not used':ok?'on, working':c.status==='untested'?'on, not tested':'on, '+(c.status==='quota'?'rate limited':c.status==='unavailable'?'busy':'error')}</span>})}</div>}
  {status&&<div><div className="section-heading"><div><h2>{status.standardized_output?'Standardized analysis':'Existing analysis format'}</h2><p>Measured standardized jobs - last 24 hours. AI processing excludes queue time; end-to-end starts at the known original posting time.</p></div></div><dl className="detail-grid">{[['AI processing median',status.timings?.processing_median],['AI processing p95',status.timings?.processing_p95],['End-to-end median',status.timings?.delivery_median],['End-to-end p95',status.timings?.delivery_p95]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{seconds(v)}</dd></div>)}</dl><p className="subtle">{status.timings?.processing_samples??0} processing samples - {status.timings?.delivery_samples??0} complete delivery samples. No speed guarantee is inferred from missing samples.</p></div>}
  </details>
  </Connections>}
  {tab==='settings'&&<Settings token={token} status={status} onSaved={v=>{S(v)}}/>}
  {tab==='cleanup'&&<Cleanup token={token} onChange={refresh}/>}
 </div>
}

function Settings({token,status,onSaved}){
 const[form,F]=useState(null),[busy,B]=useState(false),[error,E]=useState(''),[notice,N]=useState('');
 useEffect(()=>{if(status&&!form)F({enabled:status.enabled,standardized_output:!!status.standardized_output,standardized_free_only:status.standardized_free_only!==false,standardized_connection_id:status.standardized_connection_id??'',rule_parser_first:status.rule_parser_first,double_check_images:status.double_check_images,auto_send_verified:status.auto_send_verified,analysis_hold_uncertain:status.analysis_hold_uncertain,analysis_max_age_minutes:status.analysis_max_age_minutes??60,analysis_attach_own_image:status.analysis_attach_own_image??true,analysis_attach_chart:status.analysis_attach_chart??true})},[status]);
 if(!status||!form)return <section><Skeleton>Loading AI settings…</Skeleton></section>;
 const set=(k,v)=>{F(f=>({...f,[k]:v}));N('')};
 async function save(e){e.preventDefault();B(true);E('');N('');try{const body={enabled:form.enabled,standardized_output:form.standardized_output,standardized_free_only:form.standardized_free_only,standardized_connection_id:form.standardized_connection_id?Number(form.standardized_connection_id):null,rule_parser_first:form.rule_parser_first,double_check_images:form.double_check_images,auto_send_verified:form.auto_send_verified,analysis_hold_uncertain:form.analysis_hold_uncertain,analysis_max_age_minutes:Number(form.analysis_max_age_minutes)||60,analysis_attach_own_image:form.analysis_attach_own_image,analysis_attach_chart:form.analysis_attach_chart};const v=await request(token,'ai/settings','PUT',body);onSaved(v);N('AI settings saved.')}catch(e){E(e.message)}finally{B(false)}}
 return <div className="ai-form"><section><form id="ai-format" onSubmit={save} aria-busy={busy}><fieldset disabled={busy}>
  {error&&<Feedback error>{error}</Feedback>}{notice&&<Feedback>{notice}</Feedback>}
  <div className="section-heading"><div><h2>AI processing</h2><p>Choose providers and fallback order in Connections.</p></div></div>
   <label className="settings-switch"><input type="checkbox" checked={form.enabled} onChange={e=>set('enabled',e.target.checked)}/><span>Enable AI processing</span></label>
   <label className="settings-switch"><input type="checkbox" checked={form.standardized_output} onChange={e=>set('standardized_output',e.target.checked)}/><span>Standardized signals</span></label>
   <small title="Only free OpenRouter models are eligible.">New inputs and revisions only. Existing jobs keep their mode. ⓘ</small>
   {form.standardized_output&&<div className="settings-fields"><label>AI route<select value={form.standardized_free_only?'free':'selected'} onChange={e=>{set('standardized_free_only',e.target.value==='free');set('standardized_connection_id','')}}><option value="free">Automatic · free OpenRouter</option><option value="selected">Choose one free OpenRouter connection</option></select></label><label>Connection<select value={form.standardized_connection_id} onChange={e=>set('standardized_connection_id',e.target.value)}><option value="">{form.standardized_free_only?'Free connections in priority order':'Choose a saved connection'}</option>{(status.available_connections??[]).map(c=><option key={c.id} value={c.id}>{c.name} ({c.provider})</option>)}</select></label></div>}
   {form.standardized_output&&form.standardized_free_only&&!status.free_connection_ready&&<p className="notice">Confirm free-tier eligibility and disabled billing in Connections.</p>}
   {status.connection?<p className="subtle">In use: <b>{status.connection.name}</b> · {status.connection.model} · {status.connection.status}{status.fallback_count>0&&` · ${status.fallback_count} fallback${status.fallback_count>1?'s':''}`}</p>:<p className="error inline">No AI connection yet. Add one under Connections before enabling AI.</p>}
  <details className="ai-fold"><summary>Advanced</summary><h2>Accuracy rules</h2>
   <label className="settings-switch"><input type="checkbox" checked={form.rule_parser_first} onChange={e=>set('rule_parser_first',e.target.checked)}/><span>Read plain-text signals with the rule parser first (no AI quota used)</span></label>
   <label className="settings-switch"><input type="checkbox" checked={form.double_check_images} onChange={e=>set('double_check_images',e.target.checked)}/><span>Read each image twice and hold it if the two readings differ</span></label>
   <label className="settings-switch"><input type="checkbox" checked={form.auto_send_verified} onChange={e=>set('auto_send_verified',e.target.checked)}/><span>Send fully verified signals without waiting for my approval</span></label>
   <p className="subtle">Uncertain or unverifiable results always wait for you, whatever is set here.</p>
  <h2>Restricted channel analysis</h2>
   <label className="settings-switch"><input type="checkbox" checked={form.analysis_hold_uncertain} onChange={e=>set('analysis_hold_uncertain',e.target.checked)}/><span>Hold low-confidence analyses for my review instead of sending them with a warning</span></label>
   <label className="settings-switch"><input type="checkbox" checked={form.analysis_attach_own_image} onChange={e=>set('analysis_attach_own_image',e.target.checked)}/><span>For owner uploads, attach the stored original image, upscaled when small, with the analysis</span></label>
   <label className="settings-switch"><input type="checkbox" checked={form.analysis_attach_chart} onChange={e=>set('analysis_attach_chart',e.target.checked)}/><span>When no original image is selected, attach a level chart drawn from extracted prices (marked as reconstructed)</span></label>
   <div className="settings-fields"><label>Do not send posts older than (minutes)<input type="number" min="5" max="1440" value={form.analysis_max_age_minutes} onChange={e=>set('analysis_max_age_minutes',e.target.value)}/></label></div>
  </details>
  <PageAction><button form="ai-format" className="primary" disabled={busy}>{busy?'Saving…':'Save settings'}</button></PageAction>
 </fieldset></form></section></div>
}

function Sources({token,status}){
 const[rows,R]=useState(null),[busy,B]=useState(false),[error,E]=useState('');
 const[selected,SS]=useState(''),[posts,PS]=useState([]),[post,SP]=useState(''),[confirmed,CF]=useState(false),[key,K]=useState(''),[result,RS]=useState('');
 async function readPosts(){B(true);E('');PS([]);SP('');CF(false);RS('');try{PS((await request(token,`ai/sources/${selected}/posts`)).posts)}catch(e){E(e.message)}finally{B(false)}}
 async function retest(e){e.preventDefault();B(true);E('');try{const r=await request(token,`ai/sources/${selected}/retest`,'POST',{message_id:Number(post),replay_key:key,confirmed});RS(`TEST job #${r.id}: ${r.status}. See Review & history.`);CF(false)}catch(e){E(e.message)}finally{B(false)}}
 async function load(){try{R((await request(token,'ai/sources')).sources);E('')}catch(e){E(e.message)}}
 useEffect(()=>{load();const t=setInterval(load,15000);return()=>clearInterval(t)},[token]);
 async function toggle(row){const on=!row.ai_analysis;if(on&&!window.confirm(`Turn on private AI analysis for ${row.title}?\n\nYour own account must be a member of this channel. Only the analysis goes to the main group. The provider's rules may still forbid automation.`))return;B(true);E('');try{await request(token,'ai/sources/'+row.id,'PUT',{enabled:on,confirm_own_use:on});await load()}catch(e){E(e.message)}finally{B(false)}}
 return <section aria-busy={busy}><div className="section-heading"><div><h2>Restricted channels</h2><p title="New restricted channels are enabled automatically. Only verified facts and short summaries go to Main. Raw input retention follows Storage settings.">Choose which restricted channels use AI. ⓘ</p></div></div>
  {error&&<Feedback error>{error}</Feedback>}
  {status&&(!status.enabled||!status.connection_ready)&&<p className="notice" role="status">Check Connections and enable AI in Format.</p>}
  {!rows?<Skeleton>Loading…</Skeleton>:rows.length===0?<p className="subtle">No copy-restricted channels yet. Add the channel on the Sources page first.</p>:
  <div className="table-wrap"><table><thead><tr><th>Channel</th><th>Account</th><th>AI analysis</th><th>Last check</th><th>Checkpoint</th><th>Dropped</th><th>Last post</th><th>Sent</th></tr></thead><tbody>{rows.map(r=><tr key={r.id}><td>{r.title}</td><td>{r.account??'none'}</td><td><label className="settings-switch"><input type="checkbox" checked={r.ai_analysis} disabled={busy||!r.account} onChange={()=>toggle(r)}/><span>{r.ai_analysis?'On':'Off'}</span></label></td><td><span>{r.last_checked?time(r.last_checked):'Waiting'}</span></td><td>{r.last_message_id??'—'}</td><td>{r.dropped??0}</td><td>{r.last_post?time(r.last_post):'none yet'}</td><td>{r.delivered}</td></tr>)}</tbody></table></div>}
  <details className="ai-fold"><summary>Historical source TEST</summary><form onSubmit={retest}><fieldset disabled={busy}><p>Analyze one recent image and send a marked TEST to the main group. Other groups won’t receive it.</p>
   <label>Test source<select value={selected} onChange={e=>{SS(e.target.value);PS([]);SP('');CF(false);RS('')}}><option value="">Choose source</option>{(rows||[]).filter(r=>r.ai_analysis&&r.account).map(r=><option key={r.id} value={r.id}>{r.title}</option>)}</select></label>
   <button type="button" disabled={!selected||busy} onClick={readPosts}>Load recent source images</button>
   <label>Historical image<select value={post} onChange={e=>{SP(e.target.value);K(crypto.randomUUID());CF(false);RS('')}}><option value="">Choose image</option>{posts.map(p=><option key={p.id} value={p.id}>#{p.id} · {time(p.posted_at)} · {p.caption||'Image without caption'}</option>)}</select></label>
   <label className="settings-switch"><input type="checkbox" checked={confirmed} onChange={e=>CF(e.target.checked)}/><span>I authorize this historical image and caption to be sent once as a TEST with fresh AI analysis.</span></label>
   <button disabled={!post||!confirmed||busy}>Run fresh TEST</button>{result&&<p role="status">{result}</p>}
  </fieldset></form></details>
 </section>
}

function NewInput({token,onCreated}){
 const[source,SL]=useState(''),[posted,PT]=useState(''),[text,TX]=useState(''),[file,FI]=useState(null),[chart,C]=useState(false),[ok,O]=useState(false),[busy,B]=useState(false),[error,E]=useState('');
 async function submit(e){e.preventDefault();B(true);E('');try{const body={source_label:source.trim(),text:text.trim()?text:null,posted_at:posted?new Date(posted).toISOString():null,authorized:ok,reconstruct_chart:chart&&!file};if(file){if(file.size>7*1024*1024)throw new Error('Images up to 7 MB are supported');body.image_base64=await readFile(file)}await request(token,'ai/jobs','POST',body);onCreated()}catch(e){E(e.message)}finally{B(false)}}
 return <div className="ai-form"><form onSubmit={submit} aria-busy={busy}><fieldset disabled={busy}><section><div className="section-heading"><div><h2>Add an authorized input</h2><p>Use only images and text you may forward.</p></div></div>
  {error&&<Feedback error>{error}</Feedback>}
  <div className="settings-fields"><label>Where it came from<input required maxLength="200" value={source} onChange={e=>SL(e.target.value)} placeholder="e.g. Provider email, my TradingView chart"/></label><label>Image (optional)<input type="file" accept="image/png,image/jpeg,image/webp" onChange={e=>FI(e.target.files?.[0]??null)}/></label></div>
  <label>Original posting time (optional, this device's timezone)<input type="datetime-local" value={posted} onChange={e=>PT(e.target.value)}/><small className="subtle">Leave blank when unknown. Upload time is not substituted.</small></label>
  <label>Signal text or caption (optional)<textarea rows="6" maxLength="8000" value={text} onChange={e=>TX(e.target.value)} placeholder="Paste the signal text exactly as you received it"/></label>
  {!file&&<label className="settings-switch"><input type="checkbox" checked={chart} onChange={e=>C(e.target.checked)}/><span>Also send a reconstructed level chart (clearly marked as reconstructed, with SignalFlex watermark)</span></label>}
  <label className="settings-switch"><input type="checkbox" required checked={ok} onChange={e=>O(e.target.checked)}/><span>I am allowed to use and forward this input. It is not copied from a channel that restricts saving content.</span></label>
  <div className="settings-save"><span className="subtle" title="Owner uploads can be sent before analysis in standardized mode.">Restricted posts send analysis only. ⓘ</span><button className="primary" disabled={busy||!ok||(!text.trim()&&!file)}>{busy?'Adding…':'Add to AI queue'}</button></div>
 </section></fieldset></form></div>
}

function Queue({token,onChange,onAdd}){
 const[jobs,J]=useState(null),[filter,FL]=useState(''),[error,E]=useState(''),[open,OP]=useState(null),[busyId,BI]=useState(null);
 async function load(){const v=await request(token,'ai/jobs'+(filter?'?status='+filter:''));J(v.jobs)}
 async function quick(id,path,confirm){if(confirm&&!window.confirm(confirm))return;BI(id);E('');try{await request(token,'ai/jobs/'+id+'/'+path,'POST');await load();onChange()}catch(e){E(e.message)}finally{BI(null)}}
 useEffect(()=>{let active=true;load().catch(e=>{if(active)E(e.message)});const timer=setInterval(()=>load().catch(()=>{}),10000);return()=>{active=false;clearInterval(timer)}},[token,filter]);
 return <section><PageAction><button className="primary" onClick={onAdd}>Add input</button></PageAction><div className="section-heading"><div><h2>Review & history</h2><p>Every authorized input and what happened to it · Dhaka time</p></div><label className="inline-filter">Show<select value={filter} onChange={e=>FL(e.target.value)}><option value="">All</option><option value="needs_review">Needs review</option><option value="queued">Queued</option><option value="delivered">Delivered</option><option value="uncertain">Uncertain</option><option value="failed">Failed</option><option value="rejected">Rejected</option></select></label></div>
  {error&&<Feedback error>{error}</Feedback>}
  {jobs===null?(error?null:<Skeleton>Loading AI queue…</Skeleton>):jobs.length===0?<div className="empty"><div className="empty-icon"><Icon name="AI" size={26}/></div><h3>No AI inputs yet</h3><p><button onClick={onAdd}>Add input</button></p></div>:
  <div className="ai-list">{jobs.map(job=><article className="ai-entry" key={job.id}><div className="record-head"><div className="record-source"><span className="source-avatar"><Icon name="AI"/></span><div><h3 style={{overflowWrap:'anywhere'}}>{job.source_label}</h3><small>#{job.id} · {time(job.created_at)}</small></div></div><span className={'pill '+(statusTone[job.status]??'neutral')}>{statusText[job.status]??label(job.status)}</span></div>
   <details className="ai-meta"><summary>{job.has_image?"Image":"Text"} · {job.model||"Processing details"}</summary><div className="record-meta"><span>{job.has_image?'Image':'Text'}</span>{job.standardized_output&&<><span>Standardized - revision {job.revision}</span><span>{job.source_id || job.origin==='restricted_source' ? 'Analysis only' : 'Original: '+job.original_status}</span></>}{job.processing_seconds!=null&&<span>Processing: {seconds(job.processing_seconds)}</span>}{job.after_processing_seconds!=null&&<span title="Includes review and any wait before delivery">After processing: {seconds(job.after_processing_seconds)}</span>}{job.end_to_end_seconds!=null&&<span>Source to delivery: {seconds(job.end_to_end_seconds)}</span>}<span>{job.method?label(job.method):'Not processed yet'}</span>{job.model&&<span>{job.model}</span>}{job.output_kind&&<span>Output: {label(job.output_kind)}</span>}{job.delivered_at&&<span>Delivered {time(job.delivered_at)}{job.destination_message_ids.length>0&&' · #'+job.destination_message_ids.join(', #')}</span>}</div>

   </details>
  {job.issues?.length>0&&<ul className="danger-note">{job.issues.slice(0,2).map((issue,i)=><li key={i}>{issue}</li>)}{job.issues.length>2&&<li>{job.issues.length-2} more in Details</li>}</ul>}
   {job.status==='needs_review'&&job.issues?.length===0&&<small>Values verified · awaiting approval</small>}
   {job.last_error&&<p className="error inline">{job.last_error}{job.status==='queued'&&job.next_attempt_at&&new Date(job.next_attempt_at)>new Date()&&` · Tries again at ${time(job.next_attempt_at)}`}</p>}
   <div className="ai-job-actions"><button onClick={()=>OP(job.id)}>{job.status==='needs_review'?'Review':'Details'}</button>{job.status==='queued'&&<More label={'Actions for job '+job.id}><button disabled={busyId===job.id} onClick={()=>quick(job.id,'retry')}>Process now</button><button disabled={busyId===job.id} onClick={()=>quick(job.id,'reject','Cancel this input? Nothing will be sent.')}>Cancel</button></More>}</div>
  </article>)}</div>}
  {open&&<Review token={token} id={open} onClose={()=>OP(null)} onDone={()=>{OP(null);load();onChange()}}/>}
 </section>
}

function Review({token,id,onClose,onDone}){
 const[job,J]=useState(null),[text,TX]=useState(''),[img,I]=useState(''),[busy,B]=useState(false),[error,E]=useState('');
 useEffect(()=>{let url='';request(token,'ai/jobs/'+id).then(j=>{J(j);TX(j.output_text??'');const path=['reconstructed_chart','analysis_chart'].includes(j.output_kind)?'ai/jobs/'+id+'/preview':j.has_image?'ai/jobs/'+id+'/image':null;if(path)blobUrl(token,path).then(u=>{url=u;I(u)}).catch(()=>{})}).catch(e=>E(e.message));return()=>{if(url)URL.revokeObjectURL(url)}},[id]);
 async function act(path,body,confirm){if(confirm&&!window.confirm(confirm))return;B(true);E('');try{await request(token,'ai/jobs/'+id+(path?'/'+path:''),path?'POST':'DELETE',body);onDone()}catch(e){E(e.message)}finally{B(false)}}
 const [replayKey]=useState(()=>crypto.randomUUID());
 const x=job?.extraction,chart=['reconstructed_chart','analysis_chart'].includes(job?.output_kind);
 const caption=job?.source_id||job?.origin==='restricted_source'?'For analysis only. The original is not sent.':job?.standardized_output?'Original input image. Original delivery and AI reply have separate receipts.':chart?'Level chart drawn from the extracted prices and marked as reconstructed. This is what is sent.':job?.output_kind==='original_image'?'Original image. It is sent unchanged.':job?.output_kind==='analysis_image'?'Stored original image, upscaled when small, sent with the original text and analysis.':job?.origin==='restricted_source'?'Read by the AI only. This image is not sent.':'Input image.';
 return <Modal title={'AI input #'+id} busy={busy} onClose={onClose}>{!job?error?<Feedback error>{error}</Feedback>:<Skeleton>Loading…</Skeleton>:<div className="ai-review">
  {error&&<Feedback error>{error}</Feedback>}
  {img&&<figure><img src={img} alt={chart?'Reconstructed level chart':'Input image'} style={{maxWidth:'100%',borderRadius:8}}/><figcaption className="subtle">{caption}</figcaption></figure>}
  {x&&<dl className="detail-grid">{[['Symbol',x.symbol],['Direction',x.direction],['Order',x.order_type],...(x.entry_prices?.length?x.entry_prices.map((price,i)=>['Entry '+(x.entry_numbers?.[i]??i+1),price]):[['Entry'+(x.entry_numbers?.[0]>1?' '+x.entry_numbers[0]:''),x.entry_price]]),['Entry zone',x.entry_zone_low&&x.entry_zone_low+' – '+x.entry_zone_high],['Stop loss',x.stop_loss],['Take profit',x.take_profits?.map((v,i)=>x.take_profit_numbers?.length?'TP'+x.take_profit_numbers[i]+' '+v:v).join(', ')],['Support',x.support_levels?.join(', ')],['Resistance',x.resistance_levels?.join(', ')],['Zones',x.zones?.map(z=>z.label+' '+z.low+(z.high?' – '+z.high:'')).join(' · ')],['Levels',x.key_levels?.join(', ')],['Bias',x.bias],['Timeframe',x.timeframe]].filter(([,v])=>v).map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>}
  {job.standardized_output&&<><dl className="detail-grid">{[['Revision',job.revision],['Original source time',job.posted_at?time(job.posted_at):'Unknown'],['Source edited',job.source_edited_at?time(job.source_edited_at):'-'],['Original status',job.source_id || job.origin==='restricted_source' ? 'Analysis only' : job.original_status],['Original receipts',job.original_message_ids?.join(', ')||'Not confirmed'],['Analysis receipts',job.destination_message_ids?.join(', ')||'Not confirmed'],['AI processing',seconds(job.processing_seconds)],['End-to-end',seconds(job.end_to_end_seconds)]].map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>{job.original_last_error&&<p className="error">{job.original_last_error}</p>}{job.signal_data&&<details><summary>Structured signal data - version {job.signal_data.version??1}</summary><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{JSON.stringify(job.signal_data,null,2)}</pre></details>}</>}
  {job.issues?.length>0&&<ul className="danger-note">{job.issues.map((issue,i)=><li key={i}>{issue}</li>)}</ul>}
  {job.example_draft&&<React.Suspense fallback={<Skeleton>Loading example actions…</Skeleton>}><ExampleActions token={token} job={job} busy={busy} setBusy={B}/></React.Suspense>}
  {job.input_text&&<details><summary>Original text</summary><pre style={{whiteSpace:'pre-wrap'}}>{job.input_text}</pre></details>}
  {x?.visible_text&&job.has_image&&<details><summary>Text the AI read in the image</summary><pre style={{whiteSpace:'pre-wrap'}}>{x.visible_text}</pre></details>}
  {x?.verification_readings?.length>0&&<details><summary>Independent image verification</summary><pre style={{whiteSpace:'pre-wrap'}}>{JSON.stringify(x.verification_readings,null,2)}</pre></details>}
  {job.status==='needs_review'?<><label>{job.output_kind==='text'?'Message to send':'Caption to send'}<textarea rows="6" maxLength={job.output_kind==='text'?12000:4096} value={text} onChange={e=>TX(e.target.value)}/></label><p className="subtle">You may correct the text before sending. AI never changes trading values on its own.</p>
   <div className="modal-footer"><button type="button" disabled={busy} onClick={()=>act('reject',undefined,'Reject this input? Nothing will be sent.')}>Reject</button><button className="primary" disabled={busy} onClick={()=>act('approve',{output_text:text},job.issues?.length?'This result has unresolved issues. Send it anyway?':null)}>Approve and send</button></div></>
  :job.status==='queued'?<div className="modal-footer"><button disabled={busy} onClick={()=>act('reject',undefined,'Cancel this input? Nothing will be sent.')}>Cancel</button><button className="primary" disabled={busy} onClick={()=>act('retry')}>Process now</button></div>
  :job.status==='failed'?<div className="modal-footer"><button disabled={busy} onClick={()=>act('reject')}>Dismiss</button><button className="primary" disabled={busy} onClick={()=>act('retry')}>Process again</button></div>
  :job.status==='uncertain'?<><p className="notice">Telegram did not confirm this send. Check your group: it is never resent automatically.</p><div className="modal-footer"><button disabled={busy} onClick={()=>act('reject')}>It was not sent</button><button className="primary" disabled={busy} onClick={()=>act('mark-delivered',undefined,'Confirm the message is in your group?')}>It arrived</button></div></>
  :<>{job.output_text&&<details><summary>Sent text</summary><pre style={{whiteSpace:'pre-wrap'}}>{job.output_text}</pre></details>}
   {(job.standardized_output||job.origin==='restricted_source')&&x&&(job.standardized_output||x.kind!=='other')&&['delivered','failed','rejected'].includes(job.status)&&<div className="modal-footer"><button className="primary" disabled={busy} onClick={()=>act('resend',undefined,job.source_id||job.origin==='restricted_source'?'Send this analysis again without the original?':job.standardized_output?'Send this analysis again as a reply? The original will not be resent.':'Resend this saved input in the current format? If standardized mode is enabled, the original text/image will be sent again and freshly analyzed; the old record stays unchanged.')}>Resend in current format</button></div>}</>}
  {job.can_delete&&['rejected','failed','delivered'].includes(job.status)&&<div className="modal-footer">
   <button className="danger" type="button" disabled={busy} onClick={()=>act('',undefined,'Permanently delete this input, its text, picture and child revisions? Telegram messages, examples and usage totals will stay unchanged.')}>Delete</button>
  </div>}
  {job.standardized_output&&['delivered','failed','rejected'].includes(job.status)&&(job.has_image||job.input_text)&&<div className="modal-footer"><button disabled={busy} onClick={()=>act('resend',{replay_key:replayKey},job.source_id||job.origin==='restricted_source'?'Run another analysis without sending the original?':'Send this saved original text/image again and run a new AI analysis? This creates a separate test delivery; the previous record stays unchanged.')}>Run saved input again</button></div>}
 </div>}</Modal>
}

// Manual AI cleanup. Uses the same server rules as Settings -> Storage & cleanup:
// inputs waiting for review, queued or sending are never touched.
function Cleanup({token,onChange}){
 const[counts,C]=useState(null),[error,E]=useState(''),[notice,N]=useState(''),[open,O]=useState(null),[busy,B]=useState(false),[v,V]=useState(0);
 useEffect(()=>{request(token,'history/summary').then(C).catch(e=>E(e.message))},[token,v]);
 async function runNow(){if(!window.confirm('Run the automatic cleanup now? Only data past the retention limits is deleted.'))return;B(true);E('');N('');
  try{const r=await request(token,'history/cleanup-now','POST');N('Cleanup finished: '+Object.values(r.removed||{}).reduce((a,b)=>a+(+b||0),0)+' old records or files removed.');V(x=>x+1);onChange?.()}catch(e){E(e.message)}finally{B(false)}}
 const rows=[['ai','Finished AI jobs (delivered, rejected, failed)'],['ai_inputs','Stored AI inputs and images'],['ai_costs','AI call and cost log'],['ai_events','AI connection log']];
 return <section aria-busy={busy}><div className="section-heading"><div><h2>AI cleanup</h2><p title="Storage settings control raw input retention. Report totals, tokens and costs are kept permanently.">Queued, sending and review jobs stay protected. ⓘ</p></div></div>
  {error&&<Feedback error>{error}</Feedback>}{notice&&<Feedback>{notice}</Feedback>}
  <dl className="detail-grid">{rows.map(([k,name])=><div key={k}><dt>{name}</dt><dd>{counts?counts[k]:'…'}</dd></div>)}</dl>
  <div className="button-row"><button disabled={busy} onClick={runNow}>Run cleanup now</button><button disabled={busy} onClick={()=>O(['ai_inputs'])}>Clear stored images…</button><button className="danger" disabled={busy} onClick={()=>O(['ai','ai_inputs','ai_costs','ai_events'])}>Clear AI history…</button></div>
  {open&&<ClearHistory token={token} initial={open} onClose={()=>O(null)} onCleared={m=>{O(null);N(m);V(x=>x+1);onChange?.()}}/>}
 </section>
}
