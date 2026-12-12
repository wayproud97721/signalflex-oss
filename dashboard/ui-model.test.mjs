import test from 'node:test';import assert from 'node:assert/strict';import{invitationPayload,invitationState,receiptIds,membershipAction,apiErrorMessage,loginCodeInstruction,loginRetrySeconds,monitoringPages,canReconcile,isRetiredDelivery,deliveryDisplayStatus,canResendLogin}from'./ui-model.mjs';
test('member invitation cannot leak stale manager assignments',()=>{assert.deepEqual(invitationPayload({email:' x@y.com ',name:' X ',role:'member',hours:'24',accounts:[1,2]}),{email:'x@y.com',display_name:'X',role:'member',expires_hours:24,account_ids:[]})});
test('manager invite retains explicit numeric account scope',()=>{assert.deepEqual(invitationPayload({email:'x@y.com',name:'X',role:'manager',hours:48,accounts:['7',8]}).account_ids,[7,8])});
test('invitation acceptance and revocation outrank expiration',()=>{assert.equal(invitationState({consumed_at:'yes',revoked_at:'yes',expires_at:'2000-01-01'}),'Accepted');assert.equal(invitationState({revoked_at:'yes',expires_at:'2000-01-01'}),'Revoked');assert.equal(invitationState({expires_at:'2000-01-01'}),'Expired');assert.equal(invitationState({expires_at:'2099-01-01'},0),'Pending')});
test('receipts require exact positive unique safe integer identities',()=>{assert.deepEqual(receiptIds('123, 124'),[123,124]);for(const input of['','0','-1','1,1','1,','1.5','1e3','9007199254740992'])assert.throws(()=>receiptIds(input))});

test('revoked membership requires invitation, suspended can restore',()=>{assert.equal(membershipAction({role:'owner',active:true}),null);assert.equal(membershipAction({role:'member',active:true}),'suspend');assert.equal(membershipAction({role:'member',active:false,suspended:true}),'restore');assert.equal(membershipAction({role:'member',active:false,suspended:false}),'invite')});
test('validation feedback identifies fields without echoing submitted secrets',()=>{const error=apiErrorMessage({detail:[{loc:['body','token'],input:'secret-value',msg:'Invalid secret-value'}]},422);assert.match(error,/token/);assert.ok(!error.includes('secret-value'));assert.match(apiErrorMessage({},401),/expired/)});

test('Telegram app login delivery never implies SMS',()=>{assert.match(loginCodeInstruction('app'),/official Telegram service chat/);assert.match(loginCodeInstruction('app'),/not an SMS/);assert.match(loginCodeInstruction('sms'),/Check SMS/);assert.match(loginCodeInstruction('unknown'),/did not identify/)});
test('Telegram resend cooldown rounds up and never becomes negative',()=>{assert.equal(loginRetrySeconds(2001,1000),2);assert.equal(loginRetrySeconds(1000,1001),0)});

test('role navigation exposes scoped monitoring without global administration',()=>{for(const role of ['member','manager']){const pages=monitoringPages(role);for(const page of ['Delivery','History','Edits','Recovery'])assert.ok(pages.includes(page));for(const page of ['Overview','Audit','Alerts'])assert.ok(!pages.includes(page));assert.equal(canReconcile(role),false)}assert.ok(monitoringPages('manager').includes('Infrastructure'));assert.ok(!monitoringPages('member').includes('Infrastructure'));assert.equal(canReconcile('owner'),true);assert.deepEqual(monitoringPages(undefined),[]);assert.ok(monitoringPages('owner').includes('AI'));for(const role of ['member','manager'])assert.ok(!monitoringPages(role).includes('AI'))});

test('only exact retired failed jobs use restore rather than ordinary retry',()=>{assert.equal(isRetiredDelivery({status:'failed',last_error:'Configuration changed; automatic replay prohibited'}),true);assert.equal(isRetiredDelivery({status:'uncertain',last_error:'Configuration changed; automatic replay prohibited'}),false);assert.equal(isRetiredDelivery({status:'failed',last_error:'Other error'}),false)});
test('retry scheduled is a derived pending display state, not a database status',()=>{assert.equal(deliveryDisplayStatus({status:'pending',attempt_count:2,next_attempt_at:'2099-01-01'},0),'retry scheduled');assert.equal(deliveryDisplayStatus({status:'pending',attempt_count:0,next_attempt_at:'2099-01-01'},0),'pending');assert.equal(deliveryDisplayStatus({status:'delivered',attempt_count:2,next_attempt_at:'2099-01-01'},0),'delivered')});

test('resend requires provider support, elapsed cooldown, live code stage and original expiry',()=>{const d={can_resend:true,next_delivery_method:'sms',retryDeadline:1000,expiresDeadline:5000};assert.equal(canResendLogin(d,'code',1000),true);for(const [value,step,now] of [[d,'code',999],[d,'password',2000],[d,'code',5000],[{...d,can_resend:false},'code',2000],[{...d,next_delivery_method:'unknown'},'code',2000]])assert.equal(canResendLogin(value,step,now),false)});

import {accountLabelPattern} from './ui-model.mjs';
test('account labels use valid HTML pattern syntax and keep the allowed alphabet',()=>{
 const label=new RegExp('^(?:'+accountLabelPattern+')$','v');
 for (const name of ['Account_1','example-test','-']) assert.ok(label.test(name));
 for (const name of ['','two words','a/b','a.b']) assert.ok(!label.test(name));
});

import {request} from './api.js';

const standby=()=>Response.json({runtime:'standby',detail:'Runtime is waiting for exclusive ownership; retry shortly'},
 {status:503,headers:{'Retry-After':'2'}});

test('settings retry only a confirmed pre-handler standby refusal',async t=>{
 const wait=t.mock.method(globalThis,'setTimeout',fn=>fn());
 const send=t.mock.method(globalThis,'fetch',async()=>Response.json({saved:true}));
 send.mock.mockImplementationOnce(async()=>standby());
 assert.deepEqual(await request(null,'operational-settings','PUT',{enabled:true}),{saved:true});
 assert.equal(send.mock.callCount(),2);
 assert.equal(wait.mock.calls[0].arguments[1],2000);
 assert.equal(send.mock.calls[0].arguments[1].body,send.mock.calls[1].arguments[1].body);
});

test('standby retries are bounded and exclude ambiguous errors and other operations',async t=>{
 t.mock.method(globalThis,'setTimeout',fn=>fn());
 const send=t.mock.method(globalThis,'fetch',async()=>standby());
 await assert.rejects(request(null,'ai/settings','PUT'),{status:503});
 assert.equal(send.mock.callCount(),5);
 await assert.rejects(request(null,'ai/replay','POST'),{status:503});
 assert.equal(send.mock.callCount(),6);
 send.mock.mockImplementationOnce(async()=>Response.json({detail:'Unknown result'},{status:503,headers:{'Retry-After':'2'}}));
 await assert.rejects(request(null,'ai/settings','PUT'),{status:503});
 send.mock.mockImplementationOnce(async()=>{throw new TypeError('Network error')});
 await assert.rejects(request(null,'ai/settings','PUT'),TypeError);
 assert.equal(send.mock.callCount(),8);
});

import {workspaceSections} from './ui-model.mjs';
test('workspace exposes every permitted route exactly once', () => {
  for (const role of ['owner','member','manager',null]) {
    const visible = monitoringPages(role);
    const sections = workspaceSections(visible);
    assert.deepEqual(sections.flatMap(s=>s.pages).sort(), [...visible].sort());
    assert.equal(visible.includes('Bot'),role==='owner');
    assert.equal(sections.length,role==='owner'?5:role?3:0);
  }
});
