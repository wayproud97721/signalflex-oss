import PasswordField from './PasswordField.jsx';
import {Feedback, Skeleton} from './Feedback.jsx';
import React,{useEffect,useState} from 'react';import{request,time}from './api.js';import {Drawer,PageAction} from './WorkspaceKit.jsx';import More from './More.jsx';import Icon from './Icons.jsx';import './ai-connections.css';

// AI connections: several saved providers (official, OpenRouter, custom gateways), one primary plus ordered fallbacks,
// live status, the provider's exact errors, recoveries, and tokens/cost per call. Everything is read from and saved to the server.
const statusTone={ok:'success',untested:'neutral',error:'failed',quota:'warning',unavailable:'warning'};
const statusText={ok:'Working',untested:'Not tested yet',error:'Error',quota:'Rate limited',unavailable:'Service busy'};
const eventText={created:'Added',updated:'Edited',deleted:'Deleted',role_changed:'Role changed',test_ok:'Test passed',test_failed:'Test failed',error:'Error',recovered:'Recovered',fallback_used:'Fallback used'};
const eventTone={test_ok:'success',recovered:'success',error:'failed',test_failed:'failed',fallback_used:'warning'};
const money=v=>v==null?'—':Number(v)===0?'$0':'$'+Number(v).toFixed(Number(v)>=1?2:Number(v)>=0.01?4:6);
const num=v=>Number(v??0).toLocaleString();
const providerMark={gemini:['G','#215bc2'],openai:['AI','#087356'],anthropic:['C','#a54c31'],openrouter:['OR','#4d4fc7'],custom:['API','#235ec4']};
function Mark({provider}){const[t,c]=providerMark[provider]??['AI','#235ec4'];return <span className="aic-mark" style={{background:c}} aria-hidden="true">{t}</span>}
function parseHeaders(text){const out={};for(const line of text.split('\n').map(l=>l.trim()).filter(Boolean)){const i=line.indexOf(':');if(i<1)throw new Error("Each header needs the form Name: value");out[line.slice(0,i).trim()]=line.slice(i+1).trim()}return out}

export default function Connections({token,onChange,usageOnly,children}){
 const[data,D]=useState(null),[error,E]=useState(''),[editing,ED]=useState(null),[tests,TS]=useState({}),[busy,B]=useState(null),[version,V]=useState(0);
 async function load(){const v=await request(token,'ai/connections');D(v);E('')}
 useEffect(()=>{let active=true;load().catch(e=>{if(active)E(e.message)});const timer=setInterval(()=>load().catch(()=>{}),15000);return()=>{active=false;clearInterval(timer)}},[token,version]);
 const changed=()=>{V(v=>v+1);onChange?.()};
 async function act(id,fn){B(id);E('');try{await fn();changed()}catch(e){E(e.message)}finally{B(null)}}
 async function test(id){B(id);E('');TS(t=>({...t,[id]:{running:true}}));try{const r=await request(token,`ai/connections/${id}/test`,'POST');TS(t=>({...t,[id]:r.result}));changed()}catch(e){TS(t=>({...t,[id]:{ok:false,error:e.message}}))}finally{B(null)}}
 const role=(id,r)=>act(id,()=>request(token,`ai/connections/${id}/role`,'PUT',{role:r}));
 const remove=(c)=>{if(window.confirm(`Delete "${c.name}"? Its saved key is erased. Call history is kept.`))act(c.id,()=>request(token,`ai/connections/${c.id}`,'DELETE'))};
 function move(c,dir){const list=data.connections.filter(x=>x.role==='fallback');const i=list.findIndex(x=>x.id===c.id),j=i+dir;if(j<0||j>=list.length)return;[list[i],list[j]]=[list[j],list[i]];act(c.id,()=>request(token,'ai/connection-order','PUT',{ids:list.map(x=>x.id)}))}
 if(!data)return <section>{error?<Feedback error>{error}</Feedback>:<Skeleton>Loading AI connections…</Skeleton>}</section>;
 const fallbacks=data.connections.filter(c=>c.role==='fallback');
 const primary=data.connections.find(c=>c.role==='primary');
 return <div className="aic">
  {error&&<Feedback error>{error}</Feedback>}
  {usageOnly?<><Usage usage={data.usage} primary={primary}>{children}</Usage>
    <Calls token={token} version={version}/><Events events={data.events}/></>:<>
  <PageAction><button className="primary" onClick={()=>ED({})} disabled={busy!==null}>Add connection</button></PageAction>
  <section className="aic-panel">
   {!data.connections.length?<div className="empty"><Icon name="AI"/> No AI connections yet. <button onClick={()=>ED({})}>Add connection</button></div>:
   <div className="ai-providers">
    <div className="ai-provider-line ai-labels"><span>Provider</span><span>Model</span><span>Status</span><span title="USD since midnight in Dhaka, including tests">Cost today</span></div>
    {data.connections.map(c=>{
     const t=tests[c.id],rank=fallbacks.findIndex(x=>x.id===c.id);
     const daily=data.usage.today_by_connection?.find(row=>row.connection_id===c.id);
     return <React.Fragment key={c.id}>
      <div className="ai-provider-line">
        <div className="ai-identity"><Mark provider={c.provider}/><div><strong>{c.name}</strong><small>{c.provider_label}{c.provider==='custom'&&' · '+(c.api_format==='anthropic'?'Anthropic':'OpenAI')+'-compatible'}</small></div></div>
        <div>{c.model}<small>{c.role==='primary'?'Primary':c.role==='fallback'?'Fallback '+(rank+1):'Off'}</small></div>
        <span className={'pill '+(statusTone[c.status]??'neutral')}>{statusText[c.status]??c.status}</span>
        <span className="ai-today">{data.usage.today_by_connection?money(daily?.cost_usd??0):'—'}{daily?.unpriced>0&&<small>+ {daily.unpriced} unpriced</small>}</span>
        <More label={'Actions for '+c.name}>
     <button disabled={busy!==null} onClick={()=>test(c.id)}>{busy===c.id&&t?.running?'Testing…':'Test'}</button>
     <button disabled={busy!==null} onClick={()=>ED(c)}>Edit</button>
     {c.role!=='primary'&&<button disabled={busy!==null} onClick={()=>role(c.id,'primary')}>Make primary</button>}
     {c.role==='off'&&<button disabled={busy!==null} onClick={()=>role(c.id,'fallback')}>Use as fallback</button>}
     {c.role!=='off'&&<button disabled={busy!==null} onClick={()=>role(c.id,'off')}>Stop using</button>}
     <button className="danger" disabled={busy!==null} onClick={()=>remove(c)}>Delete</button>

        </More>
      </div>
    {c.status_message&&c.status!=='ok'&&!(t&&!t.running)&&<p className="error inline" role="status">{c.status_message}{c.last_error_at&&` (${time(c.last_error_at)})`}{c.paused_until&&new Date(c.paused_until)>new Date()&&` Paused until ${time(c.paused_until)}; other connections are used meanwhile.`}</p>}
    {t&&<TestResult result={t}/>}

     </React.Fragment>
    })}
   </div>}
   {!!data.connections.length&&<details className="ai-fold">
    <summary>Advanced</summary>
    <h3>Fallback order</h3>
    <p className="subtle">A failure or five-second timeout tries the next provider. The last gets more time.</p>
    {fallbacks.map((c,i)=><div className="ai-fallback" key={c.id}>
      <span>{i+1}. {c.name}</span>
      <button disabled={busy!==null||i===0} onClick={()=>move(c,-1)} aria-label={'Try '+c.name+' earlier'}>Move up</button>
      <button disabled={busy!==null||i===fallbacks.length-1} onClick={()=>move(c,1)} aria-label={'Try '+c.name+' later'}>Move down</button>
    </div>)}
    {data.connections.map(c=><div key={c.id}><h3>{c.name}</h3>
    <dl className="aic-stats"><div><dt>Latency</dt><dd>{c.last_latency_ms!=null?c.last_latency_ms+' ms':'—'}</dd></div><div><dt>Last worked</dt><dd>{c.last_ok_at?time(c.last_ok_at):'—'}</dd></div><div><dt>Price / 1M in · out</dt><dd>{c.effective_price?`${money(c.effective_price.input)} · ${money(c.effective_price.output)}`:'not set'}</dd></div><div><dt>Key</dt><dd>{c.key_masked||'missing'}</dd></div></dl>
    {c.free_tier&&<p className="subtle">Gemini free-tier route · owner confirmed billing disabled</p>}
    {c.base_url&&c.provider==='custom'&&<p className="aic-url">{c.base_url}</p>}

    </div>)}
   </details>}
  </section></>}
  {editing&&<Editor token={token} presets={data.presets} connection={editing.id?editing:null} first={data.connections.length===0} onClose={()=>ED(null)} onSaved={async(c,runTest)=>{ED(null);changed();if(runTest)await test(c.id)}}/>}
 </div>
}

function TestResult({result}){
 if(result.running)return <p className="subtle" role="status">Testing: listing models, then sending one tiny request…</p>;
 return <div className={result.ok?'notice':'error'} role="status">
  {result.ok?<>Connected. <b>{result.answered_model}</b> answered in {result.latency_ms} ms · {num(result.input_tokens)} + {num(result.output_tokens)} tokens · cost {result.cost_source==='unknown'?'unknown (no price set)':money(result.cost_usd)}.</>:<>Test failed{result.stage==='generate'?' on the test request':''}: {result.error}</>}
  {result.http_status&&!result.ok&&<> (HTTP {result.http_status})</>}
  {result.resume_at&&<> Resumes after {time(result.resume_at)}.</>}
  {result.models_count!=null&&<> {result.models_count} models offered to this key{result.model_listed===false?'; the chosen model is not in that list':''}.</>}
  {result.suggested_model&&<> Try {result.suggested_model}.</>}
  {result.list_error&&result.ok&&<> (The model list is not available from this service, which is fine.)</>}
 </div>
}

function Usage({usage,primary,children}){
 const t=usage.totals;const periods=[['today','Today (Dhaka)'],['last_7_days','Last 7 days'],['last_30_days','Last 30 days'],['all_time','All time (90 days kept)']];
 const m=t.last_30_days;const rate=m.calls?Math.round(100*m.succeeded/m.calls)+'%':'—';
 return <section className="aic-panel"><div className="aic-head"><div><h2>Usage and cost</h2><p>USD since midnight in Dhaka, including tests. No spending limit.</p></div></div>
  <div className="aic-kpis"><div><span>Cost today</span><b>{money(t.today.cost_usd)}</b><small>{num(t.today.calls)} requests</small></div><div><span>Cost, 30 days</span><b>{money(m.cost_usd)}</b><small>{num(m.calls)} requests</small></div><div><span>Success rate, 30 days</span><b>{rate}</b><small>{num(m.failed)} failed</small></div><div><span>In use now</span><b className="aic-kpi-text">{primary?primary.model:'none'}</b><small>{primary?primary.name:'Add a connection'}</small></div></div>
  <details className="aic-details"><summary>Breakdown by period and connection</summary>
  <div className="table-wrap"><table><thead><tr><th>Period</th><th>Requests</th><th>Succeeded</th><th>Failed</th><th>Tokens in / out</th><th>Cost (USD)</th></tr></thead><tbody>{periods.map(([k,name])=><tr key={k}><td>{name}</td><td>{num(t[k].calls)}</td><td>{num(t[k].succeeded)}</td><td>{num(t[k].failed)}</td><td>{num(t[k].input_tokens)} / {num(t[k].output_tokens)}</td><td>{money(t[k].cost_usd)}{t[k].unpriced>0&&<small className="subtle"> · {t[k].unpriced} without price</small>}</td></tr>)}</tbody></table></div>
  {usage.by_connection.length>0&&<div className="table-wrap"><table><thead><tr><th>Connection · model (30 days)</th><th>Requests</th><th>Failed</th><th>Tokens</th><th>Cost</th></tr></thead><tbody>{usage.by_connection.map((r,i)=><tr key={i}><td style={{overflowWrap:'anywhere'}}>{r.connection_name} · {r.model}</td><td>{num(r.calls)}</td><td>{num(r.failed)}</td><td>{num(Number(r.input_tokens)+Number(r.output_tokens))}</td><td>{money(r.cost_usd)}</td></tr>)}</tbody></table></div>}
  </details>
  {children}
 </section>
}

function Events({events}){
 return <section className="aic-panel"><div className="section-heading"><div><h2>Status history</h2><p>Errors, recoveries, tests and changes for every connection · Dhaka time</p></div></div>
  {events.length===0?<p className="subtle">Nothing yet.</p>:<ul className="ai-events">{events.map(e=><li key={e.id}><span className={'pill '+(eventTone[e.kind]??'neutral')}>{eventText[e.kind]??e.kind}</span><div><b>{e.connection_name}</b> <small className="subtle">{time(e.at)}</small>{e.message&&<p style={{overflowWrap:'anywhere'}}>{e.message}</p>}</div></li>)}</ul>}
 </section>
}

function Calls({token,version}){
 const[calls,C]=useState(null),[errorsOnly,O]=useState(false),[error,E]=useState('');
 useEffect(()=>{let active=true;request(token,'ai/calls?limit=50'+(errorsOnly?'&errors=true':'')).then(v=>{if(active){C(v.calls);E('')}}).catch(e=>{if(active)E(e.message)});return()=>{active=false}},[token,errorsOnly,version]);
 return <section className="aic-panel"><div className="section-heading"><div><h2>Recent AI calls</h2><p>Latest 50 attempts in Dhaka time.</p></div><label className="settings-switch"><input type="checkbox" checked={errorsOnly} onChange={e=>O(e.target.checked)}/><span>Errors only</span></label></div>
  {error&&<Feedback error>{error}</Feedback>}
  {calls===null?<Skeleton>Loading…</Skeleton>:calls.length===0?<p className="subtle">No AI calls yet.</p>:<div className="table-wrap"><table><thead><tr><th>Time</th><th>Connection · model</th><th>Purpose</th><th>Result</th><th>Tokens</th><th>Cost</th><th>Time taken</th></tr></thead><tbody>{calls.map(c=><tr key={c.id}><td>{time(c.at)}</td><td style={{overflowWrap:'anywhere'}}>{c.connection_name} · {c.model}{c.fallback&&<small className="subtle"> (fallback)</small>}</td><td>{c.is_test?'test':c.purpose.replaceAll('_',' ')}<small className="block-meta">{c.example_ids?.length?'Examples '+c.example_ids.map(id=>'#'+id).join(', '):'No examples'}</small></td><td style={{overflowWrap:'anywhere',maxWidth:420}}>{c.ok?<span className="pill success">OK</span>:<><span className="pill failed">{c.error_kind??'failed'}{c.http_status?' · '+c.http_status:''}</span> <small>{c.error_message}</small></>}</td><td>{num(c.input_tokens)} / {num(c.output_tokens)}</td><td>{c.ok?(c.cost_source==='unknown'?'unknown':money(c.cost_usd)):'—'}</td><td>{c.latency_ms!=null?c.latency_ms+' ms':'—'}</td></tr>)}</tbody></table></div>}
 </section>
}

function Editor({token,presets,connection,first,onClose,onSaved}){
 const editing=!!connection;
 const[f,F]=useState(()=>connection?{provider:connection.provider,free_tier:!!connection.free_tier,name:connection.name,model:connection.model,api_key:'',base_url:connection.provider==='custom'?connection.base_url:'',api_format:connection.api_format==='anthropic'?'anthropic':'openai',auth_style:connection.auth_style,headers:'',clear_headers:false,price_in:connection.price_input_per_mtok??'',price_out:connection.price_output_per_mtok??'',role:connection.role}
  :{provider:'openai',free_tier:false,name:presets.openai.label,model:'',api_key:'',base_url:'',api_format:'openai',auth_style:'default',headers:'',clear_headers:false,price_in:'',price_out:'',role:first?'primary':'fallback'});
 const[busy,B]=useState(false),[error,E]=useState('');
 const [models,setModels]=useState(()=>(connection?.models??[]).map(m=>m.id));
 const [choosing,showPicker]=useState(editing),[manual,setManual]=useState(!models.length);
 const [looking,lookup]=useState(false),[notice,setNotice]=useState("");
 const set=(k,v)=>{
  if(['api_key','base_url','headers','clear_headers','api_format','auth_style'].includes(k)){
   setModels([]);setManual(true);setNotice("");E("");
   if(!editing)showPicker(false);
  }
  F(x=>({...x,[k]:v,...(k==='api_key'||k==='model'?{free_tier:false}:{}),...(!editing&&['api_key','base_url'].includes(k)?{model:''}:{})}))
 };
 const preset=presets[f.provider];
 function pick(p){
  // A key or custom header entered for one service must not follow a provider change.
  setModels([]);showPicker(false);setManual(false);setNotice("");E("");
  F(x=>({...x,provider:p,api_key:'',headers:'',clear_headers:false,base_url:'',free_tier:false,
   name:presets[p].label,model:'',api_format:'openai',auth_style:'default',price_in:'',price_out:''}))
 }
 function access(){
  const body={};
  if(f.api_key.trim())body.api_key=f.api_key.trim();
  if(f.provider==='custom'){body.base_url=f.base_url.trim();body.api_format=f.api_format;body.auth_style=f.auth_style}
  if(f.provider!=='gemini'){if(f.clear_headers)body.extra_headers={};else if(f.headers.trim())body.extra_headers=parseHeaders(f.headers)}
  return body
 }
 async function discover(){
  lookup(true);E('');setNotice('');
  try{
   const result=await request(token,'ai/connections/models','POST',{...access(),provider:f.provider,connection_id:connection?.id});
   setModels(result.models);setManual(!result.models.length);showPicker(true);
   setNotice(result.models.length?'Choose a model. Test it when saving.':'No models listed. Enter a model ID.');
  }catch(e){E(e.message)}finally{lookup(false)}
 }
 async function save(e,runTest=true){e?.preventDefault();B(true);E('');try{
  const body={...access(),name:f.name.trim(),model:f.model.trim()};
  if(f.provider==='gemini')body.free_tier=!!f.free_tier;
  if(f.price_in!==''||f.price_out!==''){if(f.price_in===''||f.price_out==='')throw new Error('Enter both prices, or leave both empty');body.price_input_per_mtok=Number(f.price_in);body.price_output_per_mtok=Number(f.price_out)}else if(editing&&connection.price_input_per_mtok!=null)body.clear_prices=true;
  const saved=editing?await request(token,`ai/connections/${connection.id}`,'PUT',body):await request(token,'ai/connections','POST',{...body,provider:f.provider,role:f.role});
  onSaved(saved,runTest)}catch(e){E(e.message)}finally{B(false)}}
 const waiting=busy||looking;
 const ready=(editing||f.api_key.trim().length>=8)&&(f.provider!=='custom'||f.base_url.trim());
 const selectedListed=models.includes(f.model);
 function submit(e){
  e.preventDefault();
  if(waiting||!ready)return;
  if(!choosing)return discover();
  return save(e,e.nativeEvent.submitter?.value==="test")
 }
 return <Drawer title={editing?'Edit '+connection.name:'Add AI connection'} busy={waiting} onClose={onClose}
   footer={<><button type="button" disabled={waiting} onClick={onClose}>Cancel</button>
   {choosing?<><button type="submit" disabled={waiting||!ready||!f.model.trim()} form="ai-editor" value="save">Save only</button>
   <button className="primary" disabled={waiting||!ready||!f.model.trim()} type="submit" form="ai-editor" value="test">{busy?'Saving…':'Save and test'}</button></>:
   <button className="primary" disabled={waiting||!ready} form="ai-editor" type="submit">{looking?'Connecting…':'Connect'}</button>}</>}>
   <form id="ai-editor" className="ai-form" onSubmit={submit} aria-busy={waiting}><fieldset disabled={waiting}>
    {error&&<Feedback error>{error}</Feedback>}
    <label>Provider
     <select disabled={editing} value={f.provider} onChange={e=>pick(e.target.value)}>
      {Object.entries(presets).map(([id,p])=><option key={id} value={id}>{p.label}</option>)}
     </select>
    </label>
    {f.provider==='custom'&&<label>Base URL<input required type="url" placeholder="https://gateway.example/v1" value={f.base_url} onChange={e=>set('base_url',e.target.value)}/></label>}
    <label><span title="Keys are encrypted on save.">API key</span><PasswordField field="API key" autoComplete="new-password" minLength={8} maxLength={500} required={!editing} value={f.api_key} onChange={e=>set('api_key',e.target.value)} placeholder={editing?'Leave blank to keep '+connection.key_masked:preset.key_hint}/></label>
    {preset.key_url&&<small><a href={preset.key_url} target="_blank" rel="noreferrer noopener">Get an API key</a></small>}
    {!choosing?<><small>Model lookup sends no prompt.</small>
     <button type="button" disabled={!ready} onClick={()=>{showPicker(true);setManual(true)}}>Enter model ID manually</button></>:
     <>
      {notice&&<small role="status">{notice}</small>}
      {manual?<label>Model ID<input required maxLength={150} value={f.model} placeholder={preset.model||"Exact model ID"} onChange={e=>set('model',e.target.value)}/></label>:
       <label>Model<select required value={f.model} onChange={e=>set('model',e.target.value)}>
        <option value="">Choose a model</option>
        {f.model&&!selectedListed&&<option value={f.model}>{f.model} · Not listed</option>}
        {models.map(id=><option key={id} value={id}>{id}</option>)}
       </select></label>}
      <div className="button-row">
       <button type="button" disabled={!ready} onClick={discover}>{looking?'Loading…':'Load models'}</button>
       {models.length>0&&<button type="button" onClick={()=>setManual(!manual)}>{manual?'Choose from list':'Enter model ID manually'}</button>}
      </div>
      <label>Name<input required maxLength="80" value={f.name} onChange={e=>set('name',e.target.value)}/></label>
  {f.provider==='gemini'&&<><label className="settings-switch"><input type="checkbox" checked={!!f.free_tier} onChange={e=>set('free_tier',e.target.checked)}/><span>I confirmed this key's Google project has billing disabled and this model is available on the Free Tier.</span></label><p className="subtle"><span title="For Gemini free-only routing. Quota exhaustion pauses this route. No paid fallback. SignalFlex cannot check your billing account.">ⓘ</span> Check <a href="https://aistudio.google.com/projects" target="_blank" rel="noreferrer noopener">project billing</a> and <a href="https://ai.google.dev/gemini-api/docs/pricing" target="_blank" rel="noreferrer noopener">current model pricing</a>.</p></>}

     </>}
    <details className="ai-fold"><summary>Advanced</summary>
    {f.provider==='custom'&&<>
    <label>API format<select value={f.api_format} onChange={e=>set('api_format',e.target.value)}><option value="openai">OpenAI-compatible (/chat/completions)</option><option value="anthropic">Anthropic-compatible (/v1/messages)</option></select></label>
    <label>How the key is sent<select value={f.auth_style} onChange={e=>set('auth_style',e.target.value)}><option value="default">Standard for this format</option><option value="bearer">Authorization: Bearer</option><option value="x-api-key">x-api-key header</option><option value="both">Both (Bearer and x-api-key)</option><option value="api-key">api-key header (Azure style)</option></select></label>
</>}
  {!editing&&<label>Use it as<select value={f.role} onChange={e=>set('role',e.target.value)}><option value="primary">Primary (try first)</option><option value="fallback">Fallback (used when the primary fails)</option><option value="off">Saved, not used yet</option></select></label>}
  {f.provider!=='gemini'&&<label>Extra headers · one Name: value per line{editing&&connection.header_names?.length>0&&<small className="subtle"> Saved: {connection.header_names.join(', ')}. Leave empty to keep them.</small>}<textarea rows="3" value={f.headers} onChange={e=>set('headers',e.target.value)} placeholder={'HTTP-Referer: https://signalflex.example\nX-Project: signals'}/></label>}
  {editing&&connection.header_names?.length>0&&<label className="settings-switch"><input type="checkbox" checked={f.clear_headers} onChange={e=>set('clear_headers',e.target.checked)}/><span>Remove the saved extra headers</span></label>}
  <div className="settings-fields"><label>Input price, USD per 1M tokens (optional)<input type="number" min="0" step="any" value={f.price_in} onChange={e=>set('price_in',e.target.value)}/></label><label>Output price, USD per 1M tokens (optional)<input type="number" min="0" step="any" value={f.price_out} onChange={e=>set('price_out',e.target.value)}/></label></div>
  <p className="subtle">{f.provider==='openrouter'?'OpenRouter reports the actual cost of each call, so prices are optional.':f.provider==='anthropic'?'Leave empty to use Anthropic\'s list price for known Claude models.':'Enter your supplier\'s price to see the cost of each call. Without it, tokens are still counted.'}</p>

    </details>
   </fieldset></form></Drawer>
}
