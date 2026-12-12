import PasswordField from './PasswordField.jsx';
import Appearance,{SystemTheme} from './Appearance.jsx';
import React,{useState}from'react';
import{request}from'./api.js';
import LandingPage from './Landing.jsx';
import Icon from'./Icons.jsx';

// Common dialing codes first; anyone else can pick "Other" and type the full number.
export const countryCodes=[
 ['BD','+880','Bangladesh'],['IN','+91','India'],['PK','+92','Pakistan'],['NP','+977','Nepal'],['LK','+94','Sri Lanka'],
 ['AE','+971','United Arab Emirates'],['SA','+966','Saudi Arabia'],['QA','+974','Qatar'],['KW','+965','Kuwait'],['OM','+968','Oman'],
 ['MY','+60','Malaysia'],['SG','+65','Singapore'],['ID','+62','Indonesia'],['TR','+90','Turkey'],['EG','+20','Egypt'],
 ['NG','+234','Nigeria'],['ZA','+27','South Africa'],['GB','+44','United Kingdom'],['DE','+49','Germany'],['FR','+33','France'],
 ['IT','+39','Italy'],['ES','+34','Spain'],['NL','+31','Netherlands'],['US','+1','United States / Canada'],['AU','+61','Australia'],
 ['JP','+81','Japan'],['CN','+86','China'],['RU','+7','Russia'],['BR','+55','Brazil'],['MX','+52','Mexico'],
];

export function go(path){if(location.pathname!==path){history.pushState(null,'',path);dispatchEvent(new PopStateEvent('popstate'))}}

export function Brand(){
 return <a className="brand" href="/" onClick={e=>{e.preventDefault();go('/')}}><img className="brand-logo" src="/signalflex-logo.png" alt="" width="48" height="48"/>SignalFlex</a>}

function Field({label,children}){return <label>{label}{children}</label>}

export function Login({onSignedIn}){
 const[form,F]=useState({email:'',password:''}),[error,E]=useState(''),[busy,B]=useState(false);
 async function submit(e){e.preventDefault();B(true);E('');try{await request('','auth/login','POST',form);await onSignedIn()}catch(err){E(err.message)}finally{B(false)}}
 return <main className="login"><div className="login-card"><div className="access-head"><Brand/><Appearance/></div><h1>Sign in</h1><p>Use the email and password you signed up with.</p>
  {error&&<p className="error" role="alert">{error}</p>}
  <form onSubmit={submit}>
   <Field label="Email"><input type="email" autoComplete="email" required value={form.email} onChange={e=>F({...form,email:e.target.value})}/></Field>
   <Field label="Password"><PasswordField field="password" autoComplete="current-password" required value={form.password} onChange={e=>F({...form,password:e.target.value})}/></Field>
   <button className="primary" disabled={busy}>{busy?'Signing in…':'Sign in'} <Icon name="Arrow"/></button>
  </form>
  <p className="subtle">New here? <a href="/signup" onClick={e=>{e.preventDefault();go('/signup')}}>Create an account</a></p>
 <SystemTheme/>
 </div></main>
}

export function Signup({onSignedIn,ownerSetup}){
 const[form,F]=useState({display_name:'',email:'',country:'+880',number:'',password:'',confirm_password:'',setup_code:''}),[error,E]=useState(''),[busy,B]=useState(false);
 const set=key=>e=>F({...form,[key]:e.target.value});
 async function submit(e){
  e.preventDefault();E('');
  if(form.password!==form.confirm_password){E('Passwords do not match.');return}
  const digits=form.number.replace(/[^\d+]/g,'');
  const phone=form.country==='other'?digits:form.country+digits.replace(/^\+/,'').replace(/^0+/,'');
  B(true);
  try{await request('','auth/signup','POST',{display_name:form.display_name,email:form.email,phone,password:form.password,confirm_password:form.confirm_password,setup_code:form.setup_code});await onSignedIn()}
  catch(err){E(err.message)}finally{B(false)}
 }
 return <main className="login"><div className="login-card"><div className="access-head"><Brand/><Appearance/></div><h1>Create your account</h1><p>After you sign up, the workspace owner reviews and approves your account.</p>
  {error&&<p className="error" role="alert">{error}</p>}
  <form onSubmit={submit}>
   <Field label="Full name"><input autoComplete="name" maxLength={100} value={form.display_name} onChange={set('display_name')}/></Field>
   <Field label="Email"><input type="email" autoComplete="email" required value={form.email} onChange={set('email')}/></Field>
   <label>Mobile number<span className="phone-row">
    <select aria-label="Country code" value={form.country} onChange={set('country')}>{countryCodes.map(([code,dial,name])=><option key={code} value={dial}>{code} {dial} · {name}</option>)}<option value="other">Other (type +code)</option></select>
    <input type="tel" autoComplete="tel-national" required placeholder={form.country==='other'?'+15551234567':'1712345678'} value={form.number} onChange={set('number')}/>
   </span></label>
   <Field label="Password"><PasswordField field="password" autoComplete="new-password" minLength={8} maxLength={128} required value={form.password} onChange={set('password')}/></Field>
   <Field label="Confirm password"><PasswordField field="confirmation" autoComplete="new-password" minLength={8} maxLength={128} required value={form.confirm_password} onChange={set('confirm_password')}/></Field>
   {ownerSetup&&<Field label="Owner setup code (workspace owner only)"><PasswordField field="setup code" autoComplete="off" value={form.setup_code} onChange={set('setup_code')}/></Field>}
   <button className="primary" disabled={busy}>{busy?'Creating account…':'Sign up'} <Icon name="Arrow"/></button>
  </form>
  <p className="subtle">Already have an account? <a href="/login" onClick={e=>{e.preventDefault();go('/login')}}>Sign in</a></p>
 <SystemTheme/>
 </div></main>
}

export function Pending({principal,onSignOut}){
 const rejected=principal?.approval==='rejected'||principal?.active===false;
 return <main className="login"><div className="login-card"><div className="access-head"><Brand/><Appearance/></div><h1>{rejected?'Access not available':'Waiting for approval'}</h1>
  <p>{rejected?'This account does not have workspace access. Contact the workspace owner.':'Thanks for signing up. The workspace owner will review your account. Once approved, your own empty dashboard opens here.'}</p>
  <p className="subtle">Signed in as {principal?.email}</p>
  <button className="primary" onClick={()=>location.reload()}>Check again</button> <button onClick={onSignOut}>Sign out</button>
 <SystemTheme/>
 </div></main>
}

export function Landing({signedIn}){
 return <LandingPage signedIn={signedIn} go={go} Brand={Brand}/>
}
