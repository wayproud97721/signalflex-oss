// Run against a local dashboard preview with Playwright and Chrome installed:
// node profile-keyboard.test.mjs http://127.0.0.1:4173
import assert from 'node:assert/strict';
import test from 'node:test';
import {chromium} from 'playwright';

const baseURL = process.argv[2] || 'http://127.0.0.1:4173';
const origin = new URL(baseURL).origin;
assert.equal(new URL(origin).hostname, '127.0.0.1');

test('profile menu supports forward focus, arrow navigation and nested Escape', async t => {
  const browser = await chromium.launch({channel: 'chrome'});
  t.after(() => browser.close());
  const principal = {email: 'member@example.test', role: 'member', active: true, approval: 'approved'};
  for (const width of [360, 768, 1440]) {
    const page = await browser.newPage({baseURL, viewport: {width, height: 810}, serviceWorkers: 'block'});
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/api/auth-mode') return route.fulfill({json: {mode: 'password'}});
      if (url.pathname.startsWith('/api/')) return route.fulfill({json: {principal}});
      return route.continue();
    });
    await page.goto('/dashboard/team');
    const trigger = page.getByRole('button', {name: /^Profile:/});
    const navigation = page.getByRole('button', {name: 'Open navigation'});
    await page.getByRole('heading', {name: 'Your membership'}).waitFor();
    const mobile = await navigation.isVisible();
    if (mobile) await navigation.press('Enter');
    const focused = async locator => assert.ok(await locator.evaluate(el => el === document.activeElement),
      'Expected focus on ' + locator + ' at ' + width + 'px');
    await trigger.press('Enter');
    const menu = page.getByRole('menu');
    await menu.waitFor();
    const first = menu.getByRole('menuitem', {name: 'Account settings'});
    await focused(first);
    await page.keyboard.press('ArrowUp');
    await focused(menu.getByRole('menuitem', {name: 'Sign out', exact: true}));
    await page.keyboard.press('ArrowDown');
    await focused(first);
    await page.keyboard.press('Tab');
    await focused(menu.getByRole('menuitem', {name: 'My membership'}));
    await page.keyboard.press('Escape');
    await menu.waitFor({state: 'hidden'});
    await focused(trigger);
    if (mobile) {
      await page.keyboard.press('Escape');
      await focused(navigation);
    }
    await page.close();
  }
});
