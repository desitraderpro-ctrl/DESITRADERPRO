import { test, expect } from './support/isolated';

test('opens Binance production Spot and requires explicit confirmation to submit', async ({page, request}) => {
  const fakeAccount = {
    id: 'fixture', name: 'Binance Spot account', environment: 'LIVE', product: 'SPOT', enabled: true,
    status: 'CONNECTED', stale: false, error: null, identity_mask: '••••2309', key_mask: '••••0123',
    balances: [{asset: 'USDT', wallet: '30.00', available: '30.00', equity: null, unrealized: null}],
    permissions: {account_trade: true, key_trade: true, withdrawals_disabled: true, ip_restricted: true},
    position_count: null, order_count: 0, orders: [], positions: null,
    synced_at: '2026-11-28T09:00:00Z', next_sync_at: '2026-11-28T09:00:45Z',
  };
  const summary = {current: 1, configured: 1, positions: 0, orders: 0, totals: []};
  const base = '/api/v1/binance/accounts';
  await request.post('/api/v1/auth/setup', {data: {password: 'isolated Binance operator password'}});
  await page.context().addCookies(await request.storageState().then(state => state.cookies));
  let activation: any = null;
  let orders: any[] = [];
  let submissions = 0;
  await page.route('**/api/v1/binance/accounts**', async route => {
    const call = route.request();
    const path = new URL(call.url()).pathname;
    if (path === base) {
      await route.fulfill({json: {capacity: 100, accounts: [fakeAccount], summary}});
    } else if (path === base + '/fixture') {
      await route.fulfill({json: fakeAccount});
    } else if (path === base + '/fixture/spot/activate') {
      activation = call.postDataJSON();
      expect(activation).toMatchObject({symbol: 'BTCUSDT', max_order_value: '20', confirmed: true});
      activation.quote_asset = 'USDT';
      await route.fulfill({json: {activation, orders}});
    } else if (path === base + '/fixture/spot/orders') {
      submissions++;
      const order = call.postDataJSON();
      expect(order).toMatchObject({symbol: 'BTCUSDT', side: 'BUY', quantity: '0.0002', price: '75000.00', confirmed: true});
      expect(order.request_id).toMatch(/^[0-9a-f-]{36}$/);
      const result = {...order, client_id: 'dtp_fixture', exchange_order_id: '4321', state: 'NEW',
        filled_qty: '0', average_fill_price: null, error: null};
      orders = [result];
      await route.fulfill({json: result});
    } else if (path === base + '/fixture/spot') {
      await route.fulfill({json: {activation, orders}});
    } else {
      await route.abort();
    }
  });
  await page.goto('/');
  await page.getByRole('navigation', {name: 'Main navigation'}).getByRole('button', {name: 'Brokers & Accounts'}).click();
  await page.getByText('Binance accounts and Spot orders', {exact: true}).click();
  await expect(page.getByRole('heading', {name: 'Binance Account Center'})).toBeVisible();
  await page.getByRole('button', {name: 'Add Binance account'}).click();
  const onboarding = page.getByRole('dialog', {name: 'Add Binance account'});
  await expect(onboarding.getByText('Environment · Binance production')).toBeVisible();
  await expect(onboarding.getByLabel('Secret Key')).toHaveAttribute('type', 'password');
  await onboarding.getByRole('button', {name: 'Cancel', exact: true}).click();
  await page.getByRole('button', {name: 'View details'}).click();
  const details = page.getByRole('dialog', {name: fakeAccount.name});
  await details.getByLabel('Trading symbol').fill('BTCUSDT');
  await details.getByLabel('Maximum order value in quote asset').fill('20');
  await details.getByLabel('Enable real trading for this account and symbol').check();
  await details.getByRole('button', {name: 'Enable live Spot'}).click();
  await details.getByLabel('Limit price in USDT').fill('75000.00');
  await details.getByLabel('Base asset quantity').fill('0.0002');
  await details.getByRole('button', {name: 'Place live limit order'}).click();
  expect(submissions).toBe(0);
  await details.getByLabel('I confirm this live limit order').check();
  await details.getByRole('button', {name: 'Place live limit order'}).click();
  await expect(details.getByRole('table', {name: 'EA Spot order history'}).getByText('4321')).toBeVisible();
  expect(submissions).toBe(1);
});