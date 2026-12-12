import test from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createServer} from 'vite';

test('Overview renders summaries without account setup actions or individual account status',async()=>{
 const server=await createServer({optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true},appType:'custom'});
 try{
  const {default:Overview}=await server.ssrLoadModule('/Overview.jsx');
  for(const runtime of ['configuration_ready','running']){
   const html=renderToStaticMarkup(React.createElement(Overview,{data:{runtime,deliveries:{delivered:3},health:{accounts:{PRIVATE_ACCOUNT_LABEL:{connected:true}}},bot:{configured:false}},onNavigate(){}}));
   assert.match(html,/Delivery pipeline/);assert.match(html,/Delivery latency/);assert.match(html,/Media &amp; revisions/);
   for(const forbidden of ['PRIVATE_ACCOUNT_LABEL','Connect Telegram','Manage accounts','Configure delivery bot','Manage Telegram connections','Account health','Authorize your accounts'])assert.ok(!html.includes(forbidden),forbidden);
   assert.ok(!html.includes('>Configure</button>'));
  }
 }finally{await server.close()}
});

test('Overview avoids invented trends, preserves zeroes and only shows non-empty exception states', async () => {
  const server = await createServer({optimizeDeps:{noDiscovery:true,include:[]},server:{middlewareMode:true,hmr:false},appType:'custom'});
  try {
    const {default:Overview, change, Cost, visibleSources} = await server.ssrLoadModule('/Overview.jsx');
    const price = unpriced => renderToStaticMarkup(React.createElement(Cost, {row: {cost:0,unpriced}}));
    assert.equal(price(0), '<b>$0.00</b>');
    assert.match(price(1), /1 call without a reported price/);
    assert.match(price(3), /3 calls without a reported price/);
    assert.doesNotMatch(price(1), /unknown/);
    const blank = {source_id:null, messages:0, tokens:0, cost:0};
    const used = {...blank, tokens:120};
    assert.deepEqual(visibleSources([blank, used]), [used]);
    assert.equal(change(null, 1), null);
    assert.equal(change(5, 0), null);
    assert.equal(change(0, 10), '-100%');
    assert.equal(change(98.7, 97, ' pp'), '+1.7 pp');
    assert.equal(change(3.1, 3.6, 's'), '-0.5s');
    const render = props => renderToStaticMarkup(React.createElement(Overview,{owner:true,...props}));
    assert.match(render({}), /Loading overview/);
    assert.match(render({error:'offline'}), /Try again/);
    const html = render({data:{today_messages:0,unresolved_alerts:0,deliveries:{skipped:0,incomplete:0}}});
    assert.equal(html.match(/class="kpi-tile"/g).length, 4);
    assert.doesNotMatch(html,/vs yesterday|kpi-spark|kpi-incomplete|kpi-skipped/);
    assert.doesNotMatch(html,/Last backup|Not reported/);
    const audit = render({data:{activity:[
      {action:'alerts_resolved_all'}, {action:'retry_delivery:42'},
      {action:'team_approval:17:approved'}, {action:'team_approval:18:rejected'},
      {action:'retry_delivery:private-metadata'},
    ]}});
    for(const text of ['All alerts resolved','Delivery retried · #42','Member approved · #17','Member rejected · #18']){
      assert.ok(audit.includes(text),text);
    }
    assert.doesNotMatch(audit,/private-metadata/);
    const exceptions = render({data:{deliveries:{skipped:2,incomplete:1}}});
    assert.match(exceptions,/kpi-incomplete/);
    assert.match(exceptions,/kpi-skipped/);
  } finally {await server.close()}
});
