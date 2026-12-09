import {expect, test} from '@playwright/test';

test('System Health shows account-specific Binance sync and execution independently of MT5', async ({page}) => {
  const mutations: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const now = new Date().toISOString();
  const blocker = 'The Binance USDⓈ-M Futures wallet has 0 USDT.';
  const accounts = [
    {id: 'futures', name: 'Futures Desk', product: 'USDM', environment: 'LIVE', enabled: true,
      status: 'CONNECTED', stale: false, synced_at: now, last_attempt: now, next_sync_at: now,
      permissions: {key_trade: true, account_trade: true}, error: null, auto_bot_on: false, entry_blocker: blocker},
    {id: 'spot', name: 'Spot Desk', product: 'SPOT', environment: 'LIVE', enabled: false,
      status: 'DISCONNECTED', stale: true, synced_at: null, last_attempt: now, next_sync_at: null,
      permissions: null, error: 'Connection disabled'},
  ];
  await page.route('**/api/v1/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace('/api/v1', '');
    let result: unknown = [];
    if (path === '/auth/status') result = {authenticated: true, role: 'operator', scope: 'operator'};
    if (path === '/system/health') result = {api: 'ONLINE', workers: [], native_bridge: 'NOT_CONNECTED'};
    if (path === '/system/health/binance') result = {sync_worker_running: true, futures_worker_running: true, accounts};
    if (path === '/risk/summary') result = {};
    if (request.method() === 'POST') mutations.push(path);
    await route.fulfill({json: result});
  });
  await page.routeWebSocket('**/api/v1/ws', socket => {socket.onMessage(() => {});});
  await page.goto('/');
  const nav = page.getByRole('navigation', {name: 'Main navigation'});
  await nav.getByRole('button', {name: 'System Health', exact: true}).click();
  const health = page.getByRole('region', {name: 'Binance connectivity and data quality'});
  await expect(page.getByRole('heading', {name: 'Broker connections', exact: true})).toBeVisible();
  await expect(health.getByText('1 / 2', {exact: true})).toBeVisible();
  const futures = health.getByRole('article', {name: 'Binance account Futures Desk'});
  const spot = health.getByRole('article', {name: 'Binance account Spot Desk'});
  await expect(futures.getByText('USDⓈ-M Futures · LIVE')).toBeVisible();
  await expect(futures.getByText(blocker)).toBeVisible();
  await expect(futures.getByText('OFF', {exact: true})).toBeVisible();
  await expect(spot.getByRole('alert')).toContainText('Connection disabled');
  await expect(spot.getByRole('button', {name: 'Refresh account data'})).toBeDisabled();
  await futures.getByRole('button', {name: 'Refresh account data'}).click();
  await expect(futures.getByRole('status')).toContainText('Refresh requested');
  expect(mutations).toEqual(['/binance/accounts/futures/refresh']);

  for (const [width, height] of [[375, 812], [812, 375], [1440, 900]]) {
    await page.setViewportSize({width, height});
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  }
  expect(errors).toEqual([]);
});

