import{apiErrorMessage}from'./ui-model.mjs';
export async function request(token,path,method='GET',body,signal){
 const options={method,signal,credentials:'same-origin',cache:'no-store',
  headers:{...(token&&token!=='access'?{Authorization:'Bearer '+token}:{}),...(body===undefined?{}:{'Content-Type':'application/json'})},
  body:body===undefined?undefined:JSON.stringify(body)};
 // Only the pre-handler ownership fence guarantees the write never started.
 const settings=method==='PUT'&&['operational-settings','ai/settings'].includes(path);
 for(let attempt=0;;attempt++){
  const response=await fetch('/api/'+path,options);
  const data=await response.json().catch(()=>({}));
  if(response.ok)return data;
  const retryAfter=Number(response.headers.get('Retry-After'));
  if(settings&&attempt<4&&response.status===503&&data?.runtime==='standby'&&
     data.detail==='Runtime is waiting for exclusive ownership; retry shortly'&&retryAfter>0&&retryAfter<=3){
   signal?.throwIfAborted();
   await new Promise(resolve=>setTimeout(resolve,retryAfter*1000));
   signal?.throwIfAborted();
   continue;
  }
  const error=new Error(apiErrorMessage(data,response.status));
  error.status=response.status;
  if(Number.isFinite(retryAfter)&&retryAfter>0)error.retryAfter=retryAfter;
  throw error;
 }
}
export const time=value=>value?new Date(value).toLocaleString('en-GB',{timeZone:'Asia/Dhaka',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',second:'2-digit'}):'—';
export const seconds=value=>value==null?'—':Number(value).toFixed(1)+'s';
export const label=value=>String(value??'unknown').replaceAll('_',' ');
