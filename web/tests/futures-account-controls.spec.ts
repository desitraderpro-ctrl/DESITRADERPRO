import {expect, test} from './support/isolated';

test('Binance balance and execution cards share account-specific auto trading controls', async ({page}) => {
  const base = '/basket-engine/futures';
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const risk = {selected: true, btc_enabled: true, gold_enabled: false, risk_percent: '0.25'};
  const permissions = {key_trade: true, account_trade: true, withdrawals_disabled: true, ip_restricted: true};
  const accounts = [
    {id: 'first', name: 'Futures one', status: 'CONNECTED', stale: false, enabled: true, risk, permissions,
      position_count: 0, order_count: 0, balances: [{asset: 'USDT', wallet: '150.125', available: '120', equity: '152', unrealized: '2'}]},
    {id: 'second', name: 'Futures two', status: 'CONNECTED', stale: false, enabled: true, risk, permissions,
      position_count: 0, order_count: 0, balances: [{asset: 'USDT', wallet: '80', available: '70', equity: '80', unrealized: '0'}]},
    {id: 'empty', name: 'Empty Futures wallet', status: 'CONNECTED', stale: false, enabled: true, risk, permissions,
      funding_issue: 'The Binance USDⓈ-M Futures wallet has 0 USDT. Funds are required to start trading.',
      position_count: 0, order_count: 0, balances: [{asset: 'USDT', wallet: '0', available: '0', equity: '0', unrealized: '0'}]},
  ];
  const execution = {available: true, enabled_accounts: [] as string[], global_stop: false, messages: {}, baskets: []};
  const mutations: {path: string; body: unknown}[] = [];
  let verifiedAccount = '';
  await page.route('**/api/v1/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace('/api/v1', '');
    let result: unknown = [];
    if (path === '/auth/status') result = {authenticated: true, role: 'operator', scope: 'operator'};
    else if (path === '/risk/summary' || path === '/system/health') result = {};
    else if (path === base) result = {accounts, execution, signals: {}, preflights: []};
    else if (path === base + '/markets') result = {};
    else if (path === '/binance/accounts') result = {capacity: 100, accounts: [],
      summary: {current: 0, configured: 0, positions: 0, orders: 0, totals: []}};
    else if (path.endsWith('/execution/verify')) {
      expect(request.method()).toBe('GET');
      verifiedAccount = path.split('/').at(-3) ?? '';
      result = {verified_at: new Date().toISOString()};
    } else if (request.method() === 'POST') {
      const body = request.postData() ? request.postDataJSON() : null;
      mutations.push({path, body});
      if (path.endsWith('/execution/start')) execution.enabled_accounts = [path.split('/').at(-3) ?? ''];
      if (path.endsWith('/execution/stop')) execution.enabled_accounts = [];
      result = execution;
    }
    await route.fulfill({json: result});
  });
  await page.routeWebSocket('**/api/v1/ws', socket => {socket.onMessage(() => {});});
  await page.goto('/');
  const overview = page.getByRole('region', {name: 'Binance Futures', exact: true});
  await expect(overview.getByText('150.125 USDT', {exact: true})).toBeVisible();
  await overview.getByLabel('Binance account for balance').selectOption('empty');
  await expect(overview.getByText('0 USDT', {exact: true})).toHaveCount(4);
  await expect(overview.getByText(/Funds are required to start trading/)).toBeVisible();
  await expect(overview.getByRole('switch')).toBeDisabled();
  await overview.getByLabel('Binance account for balance').selectOption('second');
  await expect(overview.getByText('80 USDT', {exact: true}).first()).toBeVisible();
  await overview.getByRole('switch', {name: 'Binance Auto Bot for Futures two'}).click();
  const dialog = page.getByRole('dialog', {name: 'Start Binance Futures Auto Bot?'});
  await expect(dialog).toContainText('Futures two');
  await expect(dialog).toContainText('BTCUSDT');
  await expect(dialog.getByRole('button', {name: 'Start Auto Trading'})).toBeDisabled();
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  expect(mutations).toHaveLength(0);

  await overview.getByRole('button', {name: 'Open Binance execution controls'}).click();
  const card = page.getByRole('article', {name: 'Binance Futures account Futures two'});
  await card.getByRole('button', {name: 'Verify execution'}).click();
  await expect(card.getByRole('status')).toContainText('Execution checks passed');
  expect(verifiedAccount).toBe('second');
  expect(mutations).toHaveLength(0);
  await card.getByRole('switch').click();
  await dialog.getByRole('textbox').fill('START LIVE FUTURES');
  await dialog.getByRole('button', {name: 'Start Auto Trading'}).click();
  await expect(card.getByRole('switch')).toHaveAttribute('aria-checked', 'true');
  await expect(page.getByRole('switch', {name: 'Binance Auto Bot for Futures one'})).toHaveAttribute('aria-checked', 'false');
  expect(mutations[0]).toEqual({path: base + '/accounts/second/execution/start', body: {confirmation: 'START LIVE FUTURES'}});

  await page.getByRole('navigation', {name: 'Main navigation'}).getByRole('button', {name: 'Command Center'}).click();
  await overview.getByLabel('Binance account for balance').selectOption('second');
  await expect(overview.getByRole('switch')).toHaveAttribute('aria-checked', 'true');
  await overview.getByRole('switch').click();
  await expect(overview.getByRole('switch')).toHaveAttribute('aria-checked', 'false');
  expect(mutations[1]).toEqual({path: base + '/accounts/second/execution/stop', body: null});

  await overview.getByRole('button', {name: 'Open Binance execution controls'}).click();
  for (const [width, height] of [[375, 812], [812, 375], [1440, 900]]) {
    await page.setViewportSize({width, height});
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true);
  }
  await card.getByRole('button', {name: 'Basket settings & reconciliation'}).click();
  await expect(page.getByLabel('Futures account settings')).toHaveValue('second');
  expect(errors).toEqual([]);
});

test('each contract shows its own final signals, basket, and preflight choices', async ({page}) => {
  const base = '/basket-engine/futures';
  const now = Date.now();
  const account = {id: 'desk', name: 'Live desk', environment: 'LIVE', status: 'CONNECTED', stale: false,
    risk: {selected: true, btc_enabled: true, gold_enabled: true, mode:'MEDIUM', minimum_entries:2,
      maximum_entries:5, risk_percent:'0.25', max_loss_usdt:'10', max_notional_usdt:'200',
      max_leverage:3, minimum_free_usdt:'20', max_spread_bps:'8', max_slippage_bps:'10',
      trailing_callback_percent:'0.5'}};
  const signal = (id: string, side: string) => ({
    id, side, source_a: id + '-a', source_b: id + '-b', issued_ms: now, a_issued_ms: now-37000,
    b_issued_ms: now, confirmed_ms: now, sync_ms: 37000, expires_ms: now+60000, signal_state: 'READY',
    anchor: 100, stop: side==='BUY'?99:101, target: side==='BUY'?102:98, targets: side==='BUY'?[102,103]:[98,97],
  });
  const gold=signal('gold-final-test', 'BUY');
  const btc=signal('btc-final-test', 'SELL');
  let selected = new URLSearchParams();
  let submittedEnvironment = '';
  let savedSymbols: Record<string, unknown> | undefined;
  let cancelRequested = false;
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace('/api/v1', '');
    if (path.endsWith('/preflight/XAUUSDT')) selected = url.searchParams;
    if (path === base+'/accounts/desk' && route.request().method() === 'PUT') {
      savedSymbols = route.request().postDataJSON().symbols;
    }
    if (path === base+'/accounts/desk/baskets/goldbasketonly/cancel-pending') {
      cancelRequested = route.request().method() === 'POST';
    }
    if (path === '/binance/accounts' && route.request().method() === 'POST') {
      submittedEnvironment = route.request().postDataJSON().environment;
    }
    const value = path === '/auth/status' ? {authenticated:true, role:'operator', scope:'operator'}
      : path === base ? {accounts:[account], signals:{}, preflights:[],
        final_signals:{BTCUSDT:{active:[btc],history:[btc]},XAUUSDT:{active:[gold],history:[gold]}},
        execution:{available:true, enabled_accounts:[], messages:{}, baskets:[{
          id:'goldbasketonly', account_id:'desk', symbol:'XAUUSDT',
          plan:{side:'BUY',orchestration:{enabled:true,market_entries:1,pending_limit_entries:1}},
          state:'PROTECTED_PENDING_LIMITS', pending_until_ms:now+30_000,
          signal:{id:gold.id}, position_quantity:'0.1', entries:[
            {id:'one',kind:'MARKET',state:'FILLED',filled:'0.1'},
            {id:'two',kind:'LIMIT_GTD',state:'NEW',filled:'0',quantity:'0.1',price:'99.5'},
          ],
        }]}}
      : path === base+'/markets' ? {BTCUSDT:{status:'TRADING'},XAUUSDT:{status:'TRADING'}}
      : path === '/binance/accounts' ? {accounts:[], summary:{totals:[]}}
      : path === '/risk/summary' || path === '/system/health' ? {} : [];
    await route.fulfill({json:value});
  });
  await page.routeWebSocket('**/api/v1/ws', socket => {socket.onMessage(() => {});});
  await page.goto('/');
  await page.getByRole('region', {name:'Binance Futures',exact:true})
    .getByRole('button',{name:'Open Binance execution controls'}).click();
  await page.getByRole('article',{name:'Binance Futures account Live desk'})
    .getByRole('button',{name:'Basket settings & reconciliation'}).click();
  const goldPanel=page.getByRole('region',{name:'XAUUSDT final signals',exact:true});
  const bitcoinPanel=page.getByRole('region',{name:'BTCUSDT final signals',exact:true});
  await expect(goldPanel.getByTitle(gold.id,{exact:true})).toBeVisible();
  await expect(goldPanel.getByTitle(btc.id,{exact:true})).toHaveCount(0);
  await expect(goldPanel.getByLabel('XAUUSDT basket history')).toContainText('PROTECTED');
  await expect(goldPanel.getByText(/Agent allocation/)).toBeVisible();
  await goldPanel.getByRole('button',{name:'Cancel Pending Limits'}).click();
  await expect.poll(()=>cancelRequested).toBe(true);
  await expect(goldPanel).toContainText('LIVE · TRADING');
  await expect(bitcoinPanel.getByTitle(btc.id,{exact:true})).toBeVisible();
  await expect(bitcoinPanel.getByTitle(gold.id,{exact:true})).toHaveCount(0);
  await expect(bitcoinPanel.getByRole('table')).toHaveCount(1);
  await page.getByLabel('Contract to check').selectOption('XAUUSDT');
  await page.getByLabel('Finalized A+B signal').selectOption(gold.id);
  await page.getByRole('button',{name:'Check selected signal'}).click();
  await expect.poll(()=>selected.get('signal_id')).toBe(gold.id);
  expect(selected.has('department')).toBe(false);
  const orderControls=page.getByRole('group',{name:'XAUUSDT entry orders'});
  await orderControls.getByRole('switch',{name:'Market orders',exact:true}).check();
  await orderControls.getByRole('switch',{name:'Pending Limit orders',exact:true}).check();
  await orderControls.getByRole('switch',{name:'Agentic execution',exact:true}).check();
  await orderControls.getByLabel('Cancel unfilled limits after (seconds)').fill('15');
  await page.getByRole('button',{name:'Save account and contract settings'}).click();
  await expect.poll(()=>savedSymbols?.XAUUSDT).toMatchObject({
    market_enabled:true,pending_limit_enabled:true,agent_enabled:true,pending_limit_ttl_seconds:15,
  });
  expect(savedSymbols?.BTCUSDT).toMatchObject({market_enabled:null,pending_limit_enabled:null});
  await page.getByRole('button',{name:'Add Binance account',exact:true}).click();
  const enrollment = page.getByRole('dialog',{name:'Add Binance account'});
  await expect(enrollment.getByText('Environment · Binance production')).toBeVisible();
  await expect(enrollment.getByRole('combobox')).toHaveCount(0);
  await enrollment.getByLabel('Display name').fill('Live fixture');
  await enrollment.getByLabel('API Key',{exact:true}).fill('FixtureOnlyPublicKey0001');
  await enrollment.getByLabel('Secret Key',{exact:true}).fill('FixtureOnlySecretKey0001');
  await enrollment.getByRole('button',{name:'Verify and save'}).click();
  await expect.poll(()=>submittedEnvironment).toBe('LIVE');
  await page.setViewportSize({width:375,height:812});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
});

