import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createServer} from 'vite';

test('source rows preserve the header grid while idle and dragging', async () => {
  const vite = await createServer({
    configFile: false,
    server: {middlewareMode: true, hmr: false, watch: null},
    optimizeDeps: {noDiscovery: true},
  });
  try {
    const {AdminList} = await vite.ssrLoadModule('/AdminList.jsx');
    const columns = ['Source', 'Status', 'Collector', 'Received / sent', 'Last sync'];
    const widths = '1.55fr 108px 1.3fr 110px 142px';
    for (const dragging of [false, true]) {
      const html = renderToStaticMarkup(createElement(AdminList, {
        title: 'Sources', rows: [{id: 1}], columns, widths, cells: () => columns,
        rowProps: () => ({
          draggable: true,
          className: dragging ? 'dragging' : undefined,
          style: dragging ? {opacity: 0.5} : undefined,
        }),
      }));
      const [header, row] = html.match(/<div [^>]*role="row"[^>]*>/g);
      for (const line of [header, row]) {
        assert.ok(line.includes('grid-template-columns:' + widths + ' 32px'), line);
        assert.match(line, /class="admin-line[ "]/);
      }
      assert.match(row, /draggable="true"/);
      assert.equal(row.includes('opacity:0.5'), dragging);
      assert.equal(row.includes('dragging'), dragging);
    }
  } finally {
    await vite.close();
  }
});

import {actionSummary, alertContext} from './activity.mjs';

test('audit and overview summarize policy changes without serialised data', () => {
  const prefix = 'direct_media_policy_saved:';
  assert.equal(actionSummary(prefix+'{"source_id":3,"route_id":null,"allowed":["photo"]}'),
    'Updated media filters for source #3 → main group');
  assert.equal(actionSummary(prefix+'{"source_id":1,"route_id":2,"allowed":[]}'),
    'Blocked all content for source #1 → route #2');
  assert.match(actionSummary(prefix+'{"allowed":null}'), /^Restored defaults/);
  assert.equal(actionSummary(prefix+'{invalid'), 'Updated Direct media filters');
  assert.equal(actionSummary('mapping_assigned:{"value":1}'), 'Mapping assigned');
  assert.equal(actionSummary('password_changed'), 'Password changed');
});

test('alert context works with missing delivery records and structured errors', () => {
  const details = {reason: 'source_restricted', delivery_id: 42};
  assert.deepEqual(alertContext({source_title:'Research'},details),
    {source:'Research',reason:'Source restricted'});
  assert.equal(alertContext({},details).source, 'Delivery #42');
  assert.equal(alertContext({}, {error:{nested:true}}).reason, '—');
});
