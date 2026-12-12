// Run with Playwright and Chrome against a loopback dashboard preview.
import assert from 'node:assert/strict';
import test from 'node:test';
import {chromium} from 'playwright';

const origin = new URL(process.argv[2] || 'http://127.0.0.1:4173').origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');
const principal = {email: 'owner@example.test', role: 'owner', active: true, approval: 'approved'};
test('Main periods, dry runs and summary preview', async t => {
  const browser = await chromium.launch({channel: 'chrome'});
  t.after(() => browser.close());
  const page = await browser.newPage({baseURL: origin, serviceWorkers: 'block'});
  const errors = [];
  const prompts = [];
  const saves = [];
  let cancelAt;
  page.on('dialog', async dialog => {
    prompts.push(dialog.message());
    if (prompts.length === cancelAt) await dialog.dismiss();
    else await dialog.accept();
  });
  page.on('pageerror', e => {console.log(e.message); errors.push(e.message)});
  page.setDefaultTimeout(3500);
  const periods = ['24h','7d','30d','all','custom'];
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === '/api/history/cleanup-policy' && route.request().method() === 'PUT') {
      saves.push(route.request().postDataJSON());
      return route.fulfill({json: {}});
    }
    if (route.request().method() !== 'GET') return route.abort();
    if (!url.pathname.startsWith('/api/')) return route.continue();
    const slot = periods.indexOf(url.searchParams.get('period'));
    const totals = {tokens: 123, cost: slot, unpriced: Number(slot===1), p95:1.2, ai_p95:80.17, messages: 1, delivered: 1};
    const fixtures = {accounts: [],'auth-mode': {mode: 'password'}, overview: {runtime:'running',deliveries:{delivered:1}},
      'overview/metrics': {totals, sources:[{...totals,source_id:1,title:'Sample'},{title:'Unattributed',messages:0,source_id:null}],series:[]},
      'history/summary': {storage:{tables:[],policy:{age_hours:12,interval_hours:6,group_enabled:true,group_dry_run:true,server_dry_run:true}}},
      'daily-summary': {enabled:true}, 'daily-summary/preview': {parts:['Sample preview']}};
    return route.fulfill({json: fixtures[url.pathname.slice(5)] || {principal}});
  });
  const fits = async () => {
    assert.deepEqual(errors, []);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  };
  for (const [width,height,colorScheme] of [[360,800,'light'],[1366,768,'dark']]) {
    await page.setViewportSize({width,height});
    await page.emulateMedia({colorScheme});
    await page.goto('/dashboard/overview');
    const select = page.getByLabel('Report period');
    await page.getByText('By source',{exact:true}).click();
    for (const [i, period] of periods.entries()) {
      await select.selectOption(period);
      const summary = page.locator('.report-strip summary');
      await summary.getByText('$'+i+'.00').waitFor();
      await summary.getByText('80.2s').waitFor();
      assert.equal(await page.getByRole('cell',{name:'Unattributed'}).count(), 0);
      assert.doesNotMatch(await summary.innerText(), /unknown/i);
      const tip = summary.getByRole('button',{name:'1 call without a reported price'});
      assert.equal(await tip.count(),Number(i===1));
      if (i === 1) {
        await tip.click();
        await summary.getByText('1 call without a reported price').waitFor();
        await page.keyboard.press('Escape');
      }
      await page.getByRole('cell',{name:'Sample'}).waitFor();
      await fits();
    }
    await page.goto('/dashboard/settings');
    await page.getByRole('tab',{name:'Storage & cleanup'}).click();
    await page.getByText(/Cleanup rules/).click();
    assert.equal(await page.getByLabel('Minimum age in hours').inputValue(),'12');
    await fits();
    const server = page.getByRole('checkbox',{name:'Server dry run'});
    const main = page.getByRole('checkbox',{name:'Main dry run'});
    const save = page.getByRole('button',{name:'Save cleanup rules'});
    assert.ok(await server.isChecked() && await main.isChecked());
    await server.uncheck();
    await main.uncheck();
    const before = saves.length;
    prompts.length = 0;
    cancelAt = 2;
    await save.click();
    assert.equal(saves.length, before);
    assert.match(prompts[0], /Enable scheduled server cleanup/);
    assert.match(prompts[1], /Enable scheduled Main cleanup/);
    cancelAt = 0;
    const response = page.waitForResponse(r => r.url() === origin+'/api/history/cleanup-policy');
    await save.click();
    await response;
    assert.equal(prompts.length,4);
    assert.equal(saves.length,before+1);
    assert.ok(saves.at(-1).confirm_server && saves.at(-1).confirm_main);
    await page.getByRole('tab',{name:'Notifications & recovery'}).click();
    await page.getByRole('button',{name:'Preview today'}).click();
    await page.getByText('Sample preview').waitFor();
    const box = await page.getByRole('checkbox',{name:'Send daily summary'}).boundingBox();
    const caption = await page.getByText('Send daily summary',{exact:true}).boundingBox();
    assert.ok(caption.x > box.x && Math.abs(caption.y + caption.height/2 - box.y - box.height/2) < 3);
    await fits();
  }
});
