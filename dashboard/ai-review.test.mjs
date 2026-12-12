// Run with Playwright and Chrome against a loopback dashboard preview.
import assert from 'node:assert/strict';
import test from 'node:test';
import {chromium} from 'playwright';

const origin = new URL(process.argv[2] || 'http://127.0.0.1:4173').origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');
const principal = {email: 'owner@example.test', role: 'owner', active: true, approval: 'approved'};
const job = {id: 1, status: 'needs_review', has_image: true, output_kind: 'original_image',
  issues: [], extraction: {symbol: 'EURUSD', direction: 'BUY', timeframe: 'H1'}};

test('tall image review keeps both decisions reachable inside the dialog', async t => {
  const browser = await chromium.launch({channel: 'chrome'});
  t.after(() => browser.close());
  const page = await browser.newPage({baseURL: origin, serviceWorkers: 'block', colorScheme: 'dark'});
  page.setDefaultTimeout(4500);
  let deleted = 0;
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname === '/api/ai/jobs/1' && route.request().method() === 'DELETE') {
      deleted++;
      return route.fulfill({json: {deleted: 1}});
    }
    if (route.request().method() !== 'GET') return route.abort();
    if (!url.pathname.startsWith('/api/')) return route.continue();
    if (url.pathname.endsWith('/image')) return route.fulfill({contentType: 'image/svg+xml',
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="420" height="2200"><path d="M0 2120L400 0" stroke="blue"/></svg>'});
    const fixtures = {'auth-mode': {mode: 'password'}, 'ai/jobs': {jobs: [job]}, 'ai/jobs/1': job};
    return route.fulfill({json: fixtures[url.pathname.slice(5)] || {principal}});
  });
  for (const theme of ['light', 'dark', 'system']) {
    await page.goto('/');
    await page.evaluate(value => localStorage.setItem('signalflex.appearance', value), theme);
    await page.goto('/dashboard/ai');
    await page.getByRole('button', {name: 'Review', exact: true}).click();
    const dialog = page.getByRole('dialog');
    assert.equal(await dialog.getByRole('button', {name: 'Delete'}).count(), 0);
    await dialog.locator('img').evaluate(img => img.decode());
    for (const [width, height] of [[1920,911], [1366,768], [768,1024], [375,812]]) {
      await page.setViewportSize({width, height});
      assert.ok(await dialog.evaluate(el => {
        el.scrollTop = el.scrollHeight;
        return el.scrollTop > 0 && ['auto','scroll'].includes(getComputedStyle(el).overflowY);
      }), theme + ' ' + width);
      for (const name of ['Reject', 'Approve and send']) {
        const button = dialog.getByRole('button', {name, exact: true});
        await button.click({trial: true});
        const box = await button.boundingBox();
        assert.ok(box.y >= 0 && box.y + box.height <= height && box.x >= 0 && box.x + box.width <= width);
      }
    }
  }
  await page.keyboard.press('Escape');
  Object.assign(job, {status: 'delivered', can_delete: true});
  await page.reload();
  await page.getByRole('button', {name: 'Details', exact: true}).click();
  const remove = page.getByRole('dialog').getByRole('button', {name: 'Delete', exact: true});
  page.once('dialog', dialog => dialog.dismiss());
  await remove.click();
  assert.equal(deleted, 0);
  page.once('dialog', dialog => dialog.accept());
  await remove.click();
  await page.getByRole('dialog').waitFor({state: 'hidden'});
  assert.equal(deleted, 1);
});
