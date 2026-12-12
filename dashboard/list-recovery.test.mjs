// Run with Playwright, Chrome and a local dashboard preview:
// node list-recovery.test.mjs http://127.0.0.1:4173
import assert from 'node:assert/strict';
import test from 'node:test';
import {chromium} from 'playwright';

const baseURL = process.argv[2] || 'http://127.0.0.1:4173';
const origin = new URL(baseURL).origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');
const principal = {email: 'owner@example.test', role: 'owner', active: true, approval: 'approved'};
const button = (scope, name) => scope.getByRole('button', {name, exact: true});

test('list recovery and source titles', async t => {
  const browser = await chromium.launch({channel: 'chrome'});
  t.after(() => browser.close());
  async function open(t, path, {fail, archived = []} = {}) {
    const page = await browser.newPage({baseURL, serviceWorkers: 'block'});
    t.after(() => page.close());
    page.setDefaultTimeout(4000);
    const posts = [];
    const fixtures = {
      'auth-mode': {mode: 'password'}, 'auth/me': {principal}, session: {principal},
      team: {users: []}, overview: {}, accounts: [{id: 1, label: 'Sample', authorized: true}],
      'alerts/channels': {open: 0, telegram: {}, email: {}, heartbeat: {}},
      sources: [], mappings: [], archive: {accounts: [], sources: archived},
    };
    await page.route('**/*', route => {
      const req = route.request(), url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith('/api/')) return route.continue();
      const key = url.pathname.slice(5);
      if (key === fail || (Array.isArray(fail) && fail.includes(key))) {
        if (!Array.isArray(fail)) fail = null;
        return route.fulfill({status: 503, json: {detail: 'List unavailable'}});
      }
      if (req.method() === 'POST') {
        posts.push([key, req.postDataJSON()]);
        return route.fulfill({json: {}});
      }
      return route.fulfill({json: fixtures[key] ?? {}});
    });
    await page.goto('/dashboard/' + path);
    return {page, posts};
  }
  for (const [path, endpoint] of [['history', 'history'], ['delivery', 'deliveries']]) {
    await t.test(path + ' consolidates simultaneous read failures', async t => {
      const {page} = await open(t, path, {fail: ['record-destinations', endpoint]});
      await page.getByRole('alert').waitFor();
      await page.locator('.skeleton').waitFor({state: 'hidden'});
      assert.equal(await page.getByText('List unavailable', {exact: true}).count(), 1);
    });
  }
  await t.test('settings never reports paused while its first read is unavailable', async t => {
    const {page} = await open(t, 'settings', {fail: 'settings'});
    await page.getByRole('alert').filter({hasText: 'List unavailable'}).first().waitFor();
    assert.equal(await page.locator('.setup-steps, .skeleton').count(), 0);
    await button(page, 'Retry').click();
    await page.locator('.setup-steps').waitFor();
  });
  for (const path of ['edits', 'recovery', 'alerts', 'audit', 'team', 'ai']) {
    await t.test(path + ' stops showing a loading indicator after failure', async t => {
      const {page} = await open(t, path, {fail: path === 'ai' ? 'ai/jobs' : path});
      await page.getByRole('alert').filter({hasText: 'List unavailable'}).first().waitFor();
      assert.equal(await page.locator('.skeleton').count(), 0);
    });
  }
  for (const path of ['accounts', 'sources', 'archive']) {
    await t.test(path + ' shows a retryable error instead of loading or empty results', async t => {
      const {page} = await open(t, path, {fail: path});
      await page.getByRole('alert').waitFor();
      assert.equal(await page.locator('.skeleton, .admin-empty').count(), 0);
      await button(page, 'Retry').click();
      await page.locator(path === 'accounts' ? '.admin-line:not(.admin-labels)' : '.admin-empty').waitFor();
      assert.equal(await page.getByRole('alert').count(), 0);
    });
  }
  await t.test('manual source rejects blank names and trims padding', async t => {
    const {page, posts} = await open(t, 'sources');
    await page.locator('.admin-empty').waitFor();
    await button(page.locator('#page-action'), 'Add source').click();
    await button(page, 'Add manually').click();
    const drawer = page.getByRole('dialog');
    await drawer.getByLabel('Collect using account').selectOption('1');
    await drawer.getByLabel('Telegram peer ID').fill('-100123456789');
    const title = drawer.getByLabel('Channel title');
    await title.fill('   ');
    assert.equal(await title.evaluate(el => el.checkValidity()), false);
    await title.fill('  বাংলা test  ');
    await button(drawer, 'Add source').click();
    await drawer.waitFor({state: 'hidden'});
    assert.equal(posts[0][1].title, 'বাংলা test');
  });
  for (const title of ['  বাংলা test  ', '   ']) {
    await t.test('archive requires a nonblank match for ' + JSON.stringify(title), async t => {
      const peer_id = '-100123456789';
      const {page, posts} = await open(t, 'archive', {archived: [{id: 2, peer_id, title}]});
      await page.locator('.ledger-ellipsis').click();
      await button(page, 'Delete permanently').click();
      const drawer = page.getByRole('dialog'), input = drawer.locator('input');
      const confirm = button(drawer, 'Delete permanently');
      for (const wrong of ['', '   ', 'different']) {
        await input.fill(wrong);
        assert(await confirm.isDisabled());
      }
      await input.fill(title.trim() || peer_id);
      assert(await confirm.isEnabled());
      await confirm.click();
      await drawer.waitFor({state: 'hidden'});
      assert.deepEqual(posts, [['archive/sources/2/purge', {confirm: true}]]);
    });
  }
});
