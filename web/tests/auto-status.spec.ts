import { test, expect } from '@playwright/test';

test('active demo status follows execution controls across health, markets and dashboard', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  const execution: any = { state: 'DEMO_EXECUTION_ACTIVE', authorized: true, auto_enabled: true, auto_operational: true,
    broker_acceptance: { id: 'fixture' }, verification: { operational: true, terminal_permission: true, broker_permission: true },
    strategy_evaluations: { EURUSD: { symbol: 'EURUSD', closed_bars: 299, result: 'NO_SETUP', checked_at_utc: new Date().toISOString() } } };
  const account = { id: 'demo', nickname: 'Demo fixture', mode: 'DEMO', login: 123, broker: 'Fixture Broker', server: 'Fixture-Demo',
    status: 'CONNECTED_READ_ONLY', symbols: ['EURUSD'], risk: { risk_percent: '0.25' }, snapshot: { account: {}, positions: [], orders: [] }, execution };
  const posts: any[] = [];
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname.replace('/api/v1', '');
    let result: any = [];
    if (path === '/auth/status') result = { authenticated: true, role: 'operator' };
    if (path === '/accounts') result = [account];
    if (path === '/system/health') result = { api: 'ONLINE', workers: [{ account_id: 'demo', alive: true, pid: 12, status: 'CONNECTED_READ_ONLY' }] };
    if (path === '/risk/summary') result = { execution_enabled: execution.auto_operational, paused: !execution.auto_enabled };
    if (path === '/accounts/demo/execution/auto') {
      posts.push(req.postDataJSON());
      execution.auto_enabled = req.postDataJSON().enabled;
      execution.auto_operational = execution.auto_enabled;
      execution.state = execution.auto_enabled ? 'DEMO_EXECUTION_ACTIVE' : 'EXECUTION_DISABLED';
      result = execution;
    }
    if (path === '/accounts/demo/execution') result = execution;
    if (path === '/accounts/demo/market-data') result = { connection_status: 'CONNECTED_READ_ONLY', execution_status: execution.state,
      execution_enabled: execution.auto_operational, auto_enabled: execution.auto_enabled, streaming_status: 'STREAMING' };
    await route.fulfill({ json: result });
  });
  const nav = page.getByRole('navigation', { name: 'Main navigation' });
  await page.goto('/');
  const toggle = page.getByRole('switch', { name: 'Enable Auto Bot' });
  await expect(toggle).toHaveAttribute('aria-checked', 'true');
  await expect(toggle.locator('span')).toHaveCSS('transform', 'matrix(1, 0, 0, 1, 18, 0)');
  await toggle.click();
  expect(posts).toEqual([{ enabled: false }]);
  await expect(toggle).toHaveAttribute('aria-checked', 'false');
  await expect(toggle.locator('span')).toHaveCSS('transform', 'none');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-checked', 'true');
  await nav.getByRole('button', { name: 'System Health', exact: true }).click();
  const health = page.locator('article.account-card');
  await expect(health.getByText('CONNECTED READ ONLY', { exact: true })).toBeVisible();
  await expect(health.getByText('ON · Trading enabled', { exact: true })).toBeVisible();
  await nav.getByRole('button', { name: 'Markets', exact: true }).click();
  const market = page.getByRole('region', { name: 'MT5 live market data status' });
  await expect(market.getByText('CONNECTED READ ONLY', { exact: true })).toBeVisible();
  await expect(market.getByText('ON · Trading enabled', { exact: true })).toBeVisible();
  await nav.getByRole('button', { name: 'Live Execution', exact: true }).click();
  await expect(page.getByLabel('Strategy monitoring for Demo fixture')).toContainText('Waiting for valid setup');
  expect(errors).toEqual([]);
});
