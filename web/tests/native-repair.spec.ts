import { test, expect, type Page, type Route, type WebSocketRoute } from '@playwright/test';

// SIMULATED UI fixtures only. Every API request and WebSocket is intercepted;
// no broker terminal, credential, authorization or execution endpoint is contacted.
type Row = Record<string, any>;
const demoId = 'SIMULATED-xm-demo';
const liveId = 'SIMULATED-xm-live';
const quoteTime = 1794719092000;

function workspace(source = demoId, symbol = 'GOLD', label = 'SIMULATED quote stream'): Row {
  return {
    source_id: source, symbol, source_label: label, status: 'FRESH', data_quality: 'ESTIMATED',
    analytics_mode: 'ESTIMATED', quantity_unit: 'QUOTE_OBSERVATIONS', received_events: 987,
    quote_health: { source_timestamp_ms: quoteTime }, quote_age_ms: 250,
    classification_note: 'SIMULATED TEST DATA. Quote observations are not executed volume.',
    footprint: { status: 'INSUFFICIENT_DATA', bars: [], observed_ticks: 987, genuine_trade_side_volume: false },
    volume_profile: { levels: [] },
    cvd: { status: 'FRESH', value: 42, series: [], received_events: 987,
      data_type: 'ESTIMATED QUOTE ACTIVITY', last_update_ms: quoteTime },
    executed_cvd: { status: 'EXECUTED_DELTA_UNAVAILABLE', value: null,
      data_type: 'EXECUTED_TRADES', data_quality: 'UNAVAILABLE', received_events: 0 },
    analytics: { status: 'INSUFFICIENT_DATA', events: [], received_events: 987 },
    executed_analytics: { status: 'INSUFFICIENT_EXECUTED_VOLUME_DATA',
      data_type: 'EXECUTED_TRADES', data_quality: 'UNAVAILABLE', received_events: 0 },
    dom: { status: 'BROKER_DOM_UNAVAILABLE', bids: [], asks: [] },
    heatmap: { status: 'WAITING_FOR_REAL_DEPTH_HISTORY', snapshots: [] },
    imbalance: { status: 'BROKER_DOM_UNAVAILABLE', series: [] },
  };
}

async function simulatedPage(page: Page, options: { staleLive?: boolean; holdGoldHttp?: boolean; noGoldWs?: boolean } = {}) {
  const controls: Record<string, Row> = {};
  const accounts = [
    { id: demoId, nickname: 'SIMULATED XM Demo', mode: 'DEMO', login: 111 },
    { id: liveId, nickname: 'SIMULATED XM Live', mode: 'LIVE', login: 222 },
  ].map(account => {
    const state = account.id === liveId && options.staleLive ? 'DISCONNECTED' : account.mode + '_EXECUTION_READY';
    controls[account.id] = {
      state, authorized: true, auto_enabled: false, auto_operational: false,
      identity_hash: 'SIMULATED-' + account.id, broker_acceptance: { id: 'SIMULATED-acceptance' },
      verification: { operational: true, terminal_permission: true, broker_permission: true,
        checked_epoch: options.staleLive ? 1 : Date.now() / 1000,
        identity: { broker: 'XM SIMULATED', login: account.login, server: 'SIMULATED-' + account.mode } },
      audit_chain_valid: true, commands: [], risk: { risk_percent: '.25' },
      live_disclosure: 'SIMULATED live authorization disclosure; no broker account exists.',
    };
    return { ...account, broker: 'XM', server: 'SIMULATED-' + account.mode,
      status: 'CONNECTED_READ_ONLY', symbols: ['GOLD'], risk: { risk_percent: '.25' },
      snapshot: { account: { balance: 1000, equity: 1000, currency: 'USD' }, positions: [], orders: [] } };
  });
  const sources = accounts.map(account => ({ ...account, label: account.nickname, kind: 'BROKER',
    instruments: [{ instrument: 'XAUUSD', symbol: 'GOLD', subscribed: true }], subscribed_symbols: ['GOLD'] }));
  const fixture = {
    controls, accounts, posts: [] as { path: string; body: Row }[], unexpectedMutations: [] as string[],
    dropFirstOrder: false, holdNextAccountRefresh: false, holdAfterVerify: false,
    goldHttp: undefined as Route | undefined, accountRefresh: undefined as Route | undefined,
    goldSocket: undefined as WebSocketRoute | undefined,
  };
  await page.routeWebSocket('**/*', socket => {
    const url = new URL(socket.url());
    if (!url.pathname.startsWith('/ws/orderflow/')) return;
    const symbol = decodeURIComponent(url.pathname.split('/').pop()!);
    const source = url.searchParams.get('source_id') || demoId;
    if (symbol === 'GOLD') {
      fixture.goldSocket = socket;
      if (options.noGoldWs) return;
    }
    socket.send(JSON.stringify({ type: 'snapshot', source_id: source, symbol, revision: 1,
      data: workspace(source, symbol) }));
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname;
    if (request.method() !== 'GET') {
      const body = request.postDataJSON() || {};
      fixture.posts.push({ path, body });
      if (path === `/api/v1/accounts/${demoId}/execution/orders`) {
        if (fixture.dropFirstOrder && fixture.posts.filter(p => p.path === path).length === 1) {
          await route.abort('connectionreset'); return;
        }
        await route.fulfill({ json: { id: 'SIMULATED-one-command', state: 'QUEUED', broker_confirmed: false } }); return;
      }
      if (path === `/api/v1/accounts/${demoId}/execution/verify`) {
        if (fixture.holdAfterVerify) fixture.holdNextAccountRefresh = true;
        await route.fulfill({ json: { verification_requested: true } }); return;
      }
      fixture.unexpectedMutations.push(path);
      await route.fulfill({ status: 409, json: { detail: 'SIMULATED test forbids this mutation' } }); return;
    }
    if (path === '/api/v1/accounts') {
      if (fixture.holdNextAccountRefresh) {
        fixture.holdNextAccountRefresh = false; fixture.accountRefresh = route; return;
      }
      await route.fulfill({ json: accounts.map(a => ({ ...a, execution: controls[a.id] })) }); return;
    }
    const execution = path.match(/^\/api\/v1\/accounts\/(.+)\/execution$/);
    if (execution) { await route.fulfill({ json: controls[execution[1]] }); return; }
    if (path.startsWith('/api/orderflow/workspace/')) {
      const symbol = decodeURIComponent(path.split('/').pop()!);
      if (symbol === 'GOLD' && options.holdGoldHttp && !fixture.goldHttp) {
        fixture.goldHttp = route; return;
      }
      await route.fulfill({ json: workspace(url.searchParams.get('source_id') || demoId, symbol) }); return;
    }
    if (path.startsWith('/api/orderflow/replay/')) {
      await route.fulfill({ json: workspace(demoId, 'GOLD', 'SIMULATED recorded replay') }); return;
    }
    let result: any = [];
    if (path === '/api/v1/auth/status') result = { authenticated: true, role: 'operator', scope: 'operator' };
    if (path === '/api/v1/system/health') result = { api: 'ONLINE', workers: [], native_bridge: 'PROCESS_STARTED' };
    if (path === '/api/v1/risk/summary') result = { paused: true, default_profile: {} };
    if (path === '/api/orderflow/sources') result = { sources };
    if (path === '/api/marketdata/diagnostics') result = {
      configuration: {}, comparison: { primary_source: demoId, primary_symbol: 'GOLD', status: 'SECONDARY_FEED_UNAVAILABLE' },
      xm: { connection_status: 'CONNECTED_READ_ONLY', quote_status: 'STALE' }, statistics: {}, storage: {},
    };
    if (path === '/api/marketdata/paper') result = { records: [], mode: 'PAPER', broker_orders_sent: 0 };
    await route.fulfill({ json: result });
  });
  await page.goto('/');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: 'Order Flow', exact: true }).click();
  await page.getByRole('tab', { name: 'Gold / XAUUSD', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Data source', exact: true })).toHaveValue(demoId);
  return fixture;
}

test('SIMULATED Gold links its selected broker account without enabling trading', async ({ page }) => {
  const fixture = await simulatedPage(page);
  const broker = page.locator('.gold-execution');
  await expect(broker.locator('summary')).toHaveText('Broker execution · DEMO_EXECUTION_READY');
  await broker.locator('summary').click();
  await expect(broker.getByRole('combobox', { name: 'Trading account', exact: true })).toHaveValue(demoId);
  await expect(broker.getByRole('combobox', { name: 'Broker symbol', exact: true })).toHaveValue('GOLD');
  await expect(broker.getByRole('switch', { name: 'Auto trading for SIMULATED XM Demo 111' })).toHaveAttribute('aria-checked', 'false');
  await expect(broker.getByRole('button', { name: 'Submit demo order request' })).toBeEnabled();
  expect(fixture.posts).toEqual([]);
});

test('SIMULATED stale verification cannot advertise Live execution ready', async ({ page }) => {
  const fixture = await simulatedPage(page, { staleLive: true });
  await page.getByRole('combobox', { name: 'Data source', exact: true }).selectOption(liveId);
  await expect(page.locator('.gold-execution summary')).toHaveText('Broker execution · LIVE_NOT_AUTHORIZED');
  expect(fixture.controls[liveId].authorized).toBe(true);
  expect(fixture.controls[liveId].verification.operational).toBe(true);
  expect(fixture.posts).toEqual([]);
});

test('SIMULATED old action refresh cannot restore the previous Gold account', async ({ page }) => {
  const fixture = await simulatedPage(page); fixture.holdAfterVerify = true;
  const broker = page.locator('.gold-execution');
  await broker.locator('summary').click();
  const verify = broker.getByRole('button', { name: 'Verify execution', exact: true });
  await verify.click();
  await expect.poll(() => Boolean(fixture.accountRefresh)).toBe(true);
  await expect(verify).toBeDisabled();
  await page.getByRole('combobox', { name: 'Data source', exact: true }).selectOption(liveId);
  // Switching source remounts the broker panel closed. Open the new account.
  await broker.locator('summary').click();
  await expect(broker.getByRole('combobox', { name: 'Trading account', exact: true })).toHaveValue(liveId);
  const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/v1/accounts');
  await fixture.accountRefresh!.fulfill({ json: fixture.accounts.map(a => ({ ...a, execution: fixture.controls[a.id] })) });
  await response;
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await expect(broker.getByRole('combobox', { name: 'Trading account', exact: true })).toHaveValue(liveId);
  await expect(broker.getByRole('switch', { name: 'Auto trading for SIMULATED XM Live 222' })).toBeVisible();
  await expect(broker.getByRole('switch', { name: 'Auto trading for SIMULATED XM Demo 111' })).toHaveCount(0);
  expect(fixture.unexpectedMutations).toEqual([]);
});

test('SIMULATED lost order response retries the same idempotent request', async ({ page }) => {
  const fixture = await simulatedPage(page); fixture.dropFirstOrder = true;
  const broker = page.locator('.gold-execution');
  await broker.locator('summary').click();
  await broker.getByLabel('volume', { exact: true }).fill('0.01');
  await broker.getByLabel('stop loss', { exact: true }).fill('3800');
  await broker.getByLabel('take profit', { exact: true }).fill('4000');
  const submit = broker.getByRole('button', { name: 'Submit demo order request' });
  await submit.click();
  await expect(broker.getByRole('alert')).toBeVisible();
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect(broker.getByRole('status')).toContainText('queued');
  const posts = fixture.posts.filter(p => p.path.endsWith('/execution/orders'));
  expect(posts).toHaveLength(2);
  expect(posts[0].body.idempotency_key).toBeTruthy();
  expect(posts[1].body).toEqual(posts[0].body);
  expect(posts[0].body.symbol).toBe('GOLD');
  expect(fixture.unexpectedMutations).toEqual([]);
});

test('SIMULATED quote evidence stays separate from unavailable executed delta', async ({ page }) => {
  await simulatedPage(page);
  const executed = page.locator('.of-panel').filter({ has: page.getByRole('heading', { name: 'Cumulative Delta', exact: true }) });
  const estimated = page.locator('.of-panel').filter({ has: page.getByRole('heading', { name: 'Estimated quote direction', exact: true }) });
  await expect(executed).toContainText('EXECUTED DELTA UNAVAILABLE');
  await expect(executed.locator('p.of-note')).toContainText('Last event not received');
  await expect(executed.locator('p.of-note')).toContainText('Events 0');
  await expect(executed.locator('p.of-note')).not.toContainText('Events 987');
  await expect(estimated.locator('p.of-note')).toContainText('ESTIMATED QUOTE ACTIVITY');
  await expect(estimated.locator('p.of-note')).toContainText('Events 987');
  await expect(estimated.locator('p.of-note')).toContainText(new Date(quoteTime).toISOString());
});

test('SIMULATED late HTTP snapshot cannot replace the newer WebSocket snapshot', async ({ page }) => {
  const fixture = await simulatedPage(page, { holdGoldHttp: true });
  await expect.poll(() => Boolean(fixture.goldHttp)).toBe(true);
  await expect(page.locator('.of-provenance')).toContainText('SIMULATED quote stream');
  const response = page.waitForResponse(r => r.url().includes('/api/orderflow/workspace/GOLD'));
  await fixture.goldHttp!.fulfill({ json: workspace(demoId, 'GOLD', 'SIMULATED obsolete HTTP snapshot') });
  await response;
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await expect(page.locator('.of-provenance')).toContainText('SIMULATED quote stream');
  await expect(page.locator('.of-provenance')).not.toContainText('obsolete HTTP');
});

test('SIMULATED late HTTP snapshot cannot replace recorded replay', async ({ page }) => {
  const fixture = await simulatedPage(page, { holdGoldHttp: true, noGoldWs: true });
  await expect.poll(() => Boolean(fixture.goldHttp)).toBe(true);
  await page.getByText('Chart visibility and recorded history', { exact: true }).click();
  await page.getByLabel('Recorded start', { exact: true }).fill('2026-11-13T10:00');
  await page.getByLabel('Recorded end', { exact: true }).fill('2026-11-13T11:00');
  await page.getByRole('button', { name: 'Replay actual records' }).click();
  await expect(page.locator('.of-provenance')).toContainText('SIMULATED recorded replay');
  const response = page.waitForResponse(r => r.url().includes('/api/orderflow/workspace/GOLD'));
  await fixture.goldHttp!.fulfill({ json: workspace(demoId, 'GOLD', 'SIMULATED obsolete live snapshot') });
  await response;
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
  await expect(page.locator('.of-provenance')).toContainText('SIMULATED recorded replay');
  await expect(page.getByRole('button', { name: 'Return to live', exact: true })).toBeVisible();
});
