import { test, expect } from '@playwright/test';

test('account switches, live confirmation, broker results and mobile execution controls', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  const accounts = [
    { id: 'demo', nickname: 'Demo fixture', mode: 'DEMO', login: 123, server: 'Fixture-DEMO' },
    { id: 'live', nickname: 'Live fixture', mode: 'LIVE', login: 456, server: 'Fixture-LIVE' }
  ].map(a => ({ ...a, broker: 'Synthetic Broker', status: a.mode === 'LIVE' ? 'LIVE_LOCKED' : 'CONNECTED_READ_ONLY', symbols: ['EURUSD'],
    snapshot: { account: { balance: 1000, currency: 'USD' }, positions: [], orders: [] }, risk: { risk_percent: '0.25' } }));
  const controls: Record<string, any> = Object.fromEntries(accounts.map(a => [a.id, {
    state: a.mode === 'LIVE' ? 'LIVE_AUTHORIZATION_REQUIRED' : 'DEMO_EXECUTION_READY', identity_hash: 'identity-' + a.id,
    authorized: a.id === 'demo', auto_enabled: false, auto_operational: false,
    verification_fresh: true,
    verification: { operational: true, terminal_permission: true, broker_permission: true,
      identity: { broker: 'Synthetic Broker', login: a.login, server: a.server, mode: a.mode } },
    broker_acceptance: null, audit_chain_valid: true, commands: [],
    live_disclosure: 'Live trading risks loss of real money.'
  }]));
  const posts: { path: string, body: any }[] = [];
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname.replace('/api/v1', '');
    let result: any = [];
    if (path === '/auth/status') result = { authenticated: true, role: 'operator', scope: 'operator' };
    if (path === '/accounts') result = accounts;
    if (path === '/system/health') result = { api: 'ONLINE', workers: [] };
    if (path === '/risk/summary') result = { paused: true, default_profile: {} };
    const match = path.match(/^\/accounts\/(demo|live)\/execution(?:\/(.+))?$/);
    if (match) {
      const [, aid, action] = match;
      if (req.method() === 'POST') {
        const body = req.postDataJSON(); posts.push({ path, body });
        if (action === 'auto') controls[aid].auto_enabled = body.enabled;
        if (action === 'authorize') {
          controls[aid].authorized = true;
          controls[aid].state = 'LIVE_EXECUTION_READY';
        }
      }
      result = controls[aid];
    }
    await route.fulfill({ json: result });
  });
  await page.goto('/');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: 'Live Execution', exact: true }).click();
  const demo = page.getByRole('switch', { name: 'Auto trading for Demo fixture 123' });
  const live = page.getByRole('switch', { name: 'Auto trading for Live fixture 456' });
  await expect(demo).toBeEnabled(); await expect(live).toBeDisabled();
  await demo.click(); await expect(demo).toHaveAttribute('aria-checked', 'true');
  expect(posts[0]).toEqual({ path: '/accounts/demo/execution/auto', body: { enabled: true } });
  await expect(live).toHaveAttribute('aria-checked', 'false');
  await expect(page.getByText('Live execution available', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Enable live execution' }).click();
  const region = page.getByRole('region', { name: 'Confirm selected account action' });
  await expect(region).toContainText('456'); await expect(region).toContainText('Fixture-LIVE');
  await region.getByRole('textbox').fill('123');
  await expect(region.getByRole('button', { name: 'Confirm for this account' })).toBeDisabled();
  await region.getByRole('textbox').fill('456');
  await expect(region.getByRole('button', { name: 'Confirm for this account' })).toBeEnabled();
  await region.getByRole('button', { name: 'Confirm for this account' }).click();
  await expect.poll(() => posts.filter(post => post.path.endsWith('/authorize'))).toEqual([
    { path: '/accounts/live/execution/authorize', body: { confirmed: true, identity_hash: 'identity-live' } }
  ]);
  await expect(live).toBeEnabled(); await expect(live).toHaveAttribute('aria-checked', 'false');
  await expect(page.getByText('Live execution enabled', { exact: true })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole('heading', { name: 'Account execution controls' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(errors).toEqual([]);
});
