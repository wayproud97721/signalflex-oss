import React from 'react';import{renderToStaticMarkup}from'react-dom/server';
import test from 'node:test';import assert from 'node:assert/strict';import{createServer}from'vite';
test('destination uses discovered topic and never guesses or retains forum route for nonforum',async()=>{
 const server=await createServer({optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,hmr:false},appType:'custom'});
 try{const{destinationPayload}=await server.ssrLoadModule('/Setup.jsx');const group={is_group:true,is_forum:true,peer_id:'-100123'};const topics=[{id:9,title:'Signals',closed:false},{id:12,title:'Closed',closed:true}];
 assert.deepEqual(destinationPayload('2',group,topics,'9'),{account_id:2,peer_id:'-100123',thread_id:9});
 for(const id of['','999'])assert.throws(()=>destinationPayload('2',group,topics,id));
 assert.equal(destinationPayload('2',group,topics,'12').thread_id,12);
 assert.throws(()=>destinationPayload('2',{is_group:false},topics,'9'));
 assert.equal(destinationPayload('2',{...group,is_forum:false},topics,'9').thread_id,null);
 }finally{await server.close()}
});

test('fresh-start confirmation preserves history and never activates during render',async()=>{
 const server=await createServer({optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,hmr:false},appType:'custom'});
 try{const{FreshStartConfirmation}=await server.ssrLoadModule('/Setup.jsx');let calls=0;const html=renderToStaticMarkup(React.createElement(FreshStartConfirmation,{busy:true,onCancel(){},onConfirm(){calls++}}));assert.equal(calls,0);for(const text of ['Old queued signals and history are preserved','does not start forwarding','next whole second','Confirm new-signals-only preparation'])assert.ok(html.includes(text));assert.match(html,/disabled=""/);}finally{await server.close()}
});

import {discover, visiblePeers, validPeer, targetFields, saveSelection} from './peer-model.mjs';

test('picker keeps discoverable peers unique and excludes public and configured destinations', () => {
 const group={peer_id:'-101',title:'Private room',is_group:true,is_private:true};
 const rows=[group,group,{...group,peer_id:'-102',is_private:false},
   {...group,peer_id:'-103',title:'Desk',is_group:false,is_channel:true,restricted:true,folders:[{id:2}]}];
 assert.deepEqual(discover(rows,'groups'),[group]);
 assert.deepEqual(discover(rows,'groups',[-101]),[]);
 const sources=discover(rows,'sources');
 assert.equal(sources.length,3);
 assert.equal(visiblePeers(sources,{folder:'2',type:'channels',search:'desk'},new Map())[0].restricted,true);
 assert.deepEqual(visiblePeers(sources,{selected:true},new Map([['-101',group]])),[group]);
});

test('account or forum topic mismatch blocks destination creation', () => {
 const selected={peer_id:'-5',label:'Desk',account:'2',is_forum:true,topics:[{id:7}],topic_id:'7'};
 assert.equal(validPeer(selected,'3','groups'),false);
 assert.equal(validPeer(selected,'3','sources'),false);
 assert.throws(()=>targetFields({...selected,topic_id:'9'}));
 assert.deepEqual(targetFields(selected),{account_id:2,peer_id:-5,label:'Desk',thread_id:7});
 assert.equal(targetFields({...selected,is_forum:false}).thread_id,null);
});

test('retry selection contains only failed writes and preserves the original plan', async () => {
 const selected=new Map([['a',{peer_id:'a'}],['b',{peer_id:'b',topic_id:'7'}],['c',{peer_id:'c'}]]);
 const calls=[];
 const first=await saveSelection(selected,async item=>{
  calls.push(item.peer_id);
  if(item.peer_id==='b')throw new Error('Verification failed');
 });
 assert.deepEqual(first.saved,['a','c']);
 assert.equal(first.failed.get('b').error,'Verification failed');
 assert.equal(first.failed.get('b').topic_id,'7');
 await saveSelection(first.failed,async item=>calls.push(item.peer_id));
 assert.deepEqual(calls,['a','b','c','b']);
});
