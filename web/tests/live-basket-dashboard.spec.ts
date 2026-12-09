import { test, expect } from './support/isolated';

test('live MT5 quote and an off-grid source match show different readiness', async ({page}) => {
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator'}});
    if (path.endsWith('/basket-engine')) return route.fulfill({json:{
      global_config:{enabled:true}, status:'LIVE ACCOUNT ENROLLMENT REQUIRED',
      department_status:'AVAILABLE', active_baskets:0, signals:[], kill:false,
      accounts:[{id:'live-fixture',login:123,mode:'LIVE',nickname:'Fixture live',broker:'Fixture',
        connected:true,connection:'LIVE_LOCKED',reasons:[],config:{enabled:false}}],
      department_feed:{status:'LIVE',quote_age_ms:604,reference_status:'BINANCE_REFERENCE_AGE',
        current_matches:0,eligible_signals:0,latest_match:{action:'SELL',
          confirmed_at_ms:Date.now()-5000,status:'SIGNAL_EXPIRED',blocker:'PLAN_OFF_BROKER_GRID'}},
    }});
    return route.fulfill({json:path.endsWith('/accounts') ? [] : {}});
  });

  await page.goto('/');
  await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
  const global = page.getByRole('region',{name:'Global execution'});
  await expect(global.getByText('LIVE · 604 ms old')).toBeVisible();
  await expect(global.getByText('BINANCE REFERENCE AGE')).toBeVisible();
  await expect(global.getByText(/Latest A\+B match SELL.*PLAN OFF BROKER GRID/)).toBeVisible();
  await expect(global.getByText('LIVE ACCOUNT ENROLLMENT REQUIRED')).toBeVisible();
  const execution = page.getByRole('heading',{name:'Live execution monitor',exact:true}).locator('../..');
  await expect(execution.getByRole('status')).toHaveText('Waiting for a new matching Department A + Department B XAUUSD signal.');
  await expect(execution.getByText(/Latest A\+B match SELL.*SIGNAL EXPIRED.*PLAN OFF BROKER GRID/)).toBeVisible();
});

test('the empty execution journal displays a current distribution retry', async ({page}) => {
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator'}});
    if (path.endsWith('/basket-engine')) return route.fulfill({json:{
      global_config:{enabled:false}, demo_global_config:{enabled:true}, status:'LIVE ACCOUNT REQUIRED',
      demo_status:'DEMO ACTIVE', department_status:'AVAILABLE', active_baskets:0, signals:[], kill:false, accounts:[],
      department_feed:{status:'LIVE',quote_age_ms:604,reference_status:'ALIGNED',current_matches:1,eligible_signals:1,
        latest_match:{action:'SELL',confirmed_at_ms:Date.now()-180,status:'LIVE_SIGNALS_AVAILABLE'}},
      distribution_attempt:{signal_id:'fixture-final',status:'RETRYING',reason:'EXECUTION_JOURNAL_BUSY',
        attempted_at_ms:Date.now()},
    }});
    return route.fulfill({json:path.endsWith('/accounts') ? [] : {}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
  const execution = page.getByRole('heading',{name:'Live execution monitor',exact:true}).locator('../..');
  await expect(execution.getByRole('status')).toHaveText('Department C has an approved XAUUSD signal awaiting distribution.');
  await expect(execution.getByText(/Latest distribution attempt.*RETRYING.*EXECUTION JOURNAL BUSY/)).toBeVisible();
});

test('MT5 basket profit monitor distinguishes estimates from confirmed deals and saves per-entry targets', async ({page}) => {
  let saved: Record<string, unknown> | undefined;
  await page.route('**/api/v1/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator',scope:'operator'}});
    if (request.method() === 'PUT' && path.endsWith('/basket-engine/accounts/a')) {
      saved = request.postDataJSON();
      return route.fulfill({json:{}});
    }
    if (path.endsWith('/basket-engine')) return route.fulfill({json:{
      global_config:{enabled:false}, status:'LIVE ACCOUNT REQUIRED',
      demo_global_config:{enabled:false}, demo_status:'DEMO READY', kill:false, active_baskets:1,
      department_status:'AVAILABLE', signals:[],
      accounts:[{id:'a',login:123,mode:'DEMO',nickname:'Gold demo',broker:'Fixture',connected:true,
        connection:'CONNECTED_READ_ONLY',reasons:[],currency:'USD',config:{
          enabled:false,broker_symbol:'',execution_mode:'AGGRESSIVE',individual_lot:.01,min_entries:2,
          trades_per_signal:5,entry_interval_ms:250,micro_profit_min_net:.01,profit_target:1,
          trailing_enabled:false,basket_profit_enabled:true,individual_targets:[null,.2],
        }}],
      active_profit_baskets:[{id:'basket-1',account_id:'a',symbol:'XAUUSD',state:'ACTIVE',
        profit_target:1,trailing_enabled:true,close:{state:'FILLED',broker_confirmed:true,latency_ms:52},
        capture_profit:{margin_mode:'NETTING',realized_net:.2,floating_net:-.1,net_pnl:.1,entries:[
          {id:'e1',target:.1,filled_volume:.01,remaining_volume:0,realized_net:.2,
            closing_status:'CLOSED',opening_deals:[100],closing_deals:[200]},
          {id:'e2',target:.2,filled_volume:.01,remaining_volume:.01,realized_net:0,
            closing_status:'OPEN',floating_net:-.1,opening_deals:[101],closing_deals:[]},
        ]}}],
    }});
    return route.fulfill({json:path.endsWith('/accounts') ? [] : {}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
  const monitor = page.getByRole('region',{name:'Live basket profit monitor'});
  await monitor.getByText(/estimated basket net/).click();
  await expect(monitor.getByText(/0.2 USD realized net/)).toBeVisible();
  await expect(monitor.getByText('CLOSED · 200')).toBeVisible();
  await expect(monitor.getByText(/Broker confirmed.*52.0 ms/)).toBeVisible();
  await page.getByRole('button',{name:'Edit settings'}).click();
  await expect(page.getByRole('spinbutton',{name:'Entry 2 net profit target'})).toHaveValue('0.2');
  await expect(page.getByRole('spinbutton',{name:'Entry 5 net profit target'})).toBeVisible();
  await page.getByRole('spinbutton',{name:'Entry 3 net profit target'}).fill('0.35');
  await page.getByRole('checkbox',{name:'Close independently eligible entries'}).uncheck();
  await page.getByRole('button',{name:'Save settings'}).click();
  await expect.poll(()=>saved?.individual_targets).toEqual([null,.2,.35]);
  expect(saved?.partial_profit_enabled).toBe(false);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test('pending report refresh stays usable and demo-only workspace opens live account setup', async ({page}) => {
  let reads = 0;
  const writes: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (request.method() !== 'GET') writes.push(path);
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator'}});
    if (path === '/api/v1/basket-engine') {
      if (++reads === 1) return route.fulfill({status:202,json:{refreshing:true}});
      return route.fulfill({json:{
        global_config:{enabled:true,max_exposure_units:100}, status:'LIVE ACCOUNT REQUIRED',
        demo_global_config:{enabled:true,max_exposure_units:100}, demo_status:'DEMO ACTIVE',
        department_status:'AVAILABLE', active_baskets:0, signals:[], kill:false,
        accounts:[{id:'a',login:123,mode:'DEMO',nickname:'Demo MT5',broker:'Fixture',connected:true,
          connection:'CONNECTED_READ_ONLY',reasons:[],config:{enabled:true}}],
      }});
    }
    return route.fulfill({json:path.endsWith('/risk/summary')||path.endsWith('/system/health') ? {} : []});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
  await expect(page.getByText('LIVE ACCOUNT REQUIRED',{exact:true})).toBeVisible();
  expect(reads).toBeGreaterThanOrEqual(2);
  await expect(page.getByRole('alert')).toHaveCount(0);
  await page.getByRole('button',{name:'Connect a live MT5 account'}).click();
  await expect(page.getByRole('dialog').getByRole('combobox',{name:/Account mode/})).toHaveValue('LIVE');
  expect(writes).toEqual([]);
});

test('Basket Engine clears a timeout when background refresh recovers', async ({page}) => {
  await page.clock.install();
  await page.routeWebSocket('**/api/v1/ws', () => {});
  let requests = 0;
  let releaseFirst!: () => void;
  const firstRequest = new Promise<void>(resolve => {releaseFirst = resolve;});
  const writes: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (request.method() !== 'GET') writes.push(path);
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator'}});
    if (path === '/api/v1/basket-engine') {
      requests++;
      if (requests === 1) await firstRequest;
      return route.fulfill({json:{
        global_config:{enabled:false,max_exposure_units:100}, status:'LIVE BLOCKED',
        demo_global_config:{enabled:false,max_exposure_units:100}, demo_status:'DEMO BLOCKED',
        department_status:'AVAILABLE', active_baskets:0, signals:[], accounts:[], kill:false,
      }}).catch(() => {});
    }
    return route.fulfill({json:path.endsWith('/accounts') ? [] : {}});
  });
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
    await expect.poll(() => requests).toBe(1);
    await page.clock.runFor(15001);
    await expect(page.getByRole('alert')).toContainText('timed out after 15 seconds');
    expect(requests).toBe(1);
    releaseFirst();
    await page.clock.runFor(3100);
    await expect(page.getByRole('heading',{name:'Global execution'})).toBeVisible();
    await expect(page.getByRole('alert')).toHaveCount(0);
    expect(writes).toEqual([]);
  } finally {
    releaseFirst();
  }
});

test('turning on a demo basket uses only demo controls', async ({page}) => {
  const writes: string[] = [];
  let enrolled = false, started = false;
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname;
    if (route.request().method() === 'PUT') {
      writes.push(path + url.search);
      const enabled = route.request().postDataJSON().enabled;
      if (path.endsWith('/settings')) started = enabled;
      else enrolled = enabled;
      return route.fulfill({json:{}});
    }
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator',scope:'operator'}});
    if (path.endsWith('/basket-engine')) return route.fulfill({json:{
      global_config:{enabled:false,max_exposure_units:100}, status:'LIVE BLOCKED',
      demo_global_config:{enabled:started,max_exposure_units:100},demo_status:started?'DEMO ACTIVE':'DEMO READY',
      department_status:'AVAILABLE',active_baskets:0,signals:[],kill:false,
      accounts:[{id:'demo',mode:'DEMO',nickname:'XM',login:100,broker:'XM',connected:true,
        connection:'CONNECTED_READ_ONLY',reasons:[],mapped_symbol:'GOLD',config:{enabled:enrolled,risk_percent:0.5,trades_per_signal:2}}]
    }});
    return route.fulfill({json:path.endsWith('/accounts') ? [] : {}});
  });
  page.on('dialog', dialog => dialog.accept());
  await page.goto('/');
  await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
  await expect(page.getByText('Entries off',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Enable demo account entries'}).click();
  await expect(page.getByText('Enrolled · demo entries stopped')).toBeVisible();
  await page.getByRole('button',{name:'Start demo basket entries'}).click();
  await expect(page.getByText('Entries on',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Stop demo basket entries'}).click();
  await expect(page.getByText('Enrolled · demo entries stopped')).toBeVisible();
  await expect(page.getByRole('switch',{name:'Micro-profit auto close for XM'})).toHaveAttribute('aria-checked','true');
  expect(writes).toEqual(['/api/v1/basket-engine/accounts/demo?mode=DEMO','/api/v1/basket-engine/settings?mode=DEMO','/api/v1/basket-engine/settings?mode=DEMO']);
});

test('live basket dashboard distinguishes intentions, fills, and partial fills', async ({page}) => {
  const writes: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    if (request.method() !== 'GET') writes.push(path);
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator',scope:'operator'}});
    if (path.endsWith('/basket-engine')) return route.fulfill({json:{
      global_config:{enabled:false,max_exposure_units:100}, status:'LIVE BLOCKED', kill:false,
      department_status:'AVAILABLE', active_baskets:1,
      accounts:[{id:'a',login:123,mode:'LIVE',nickname:'Isolated account',broker:'Fixture',connected:true,
        connection:'CONNECTED_READ_ONLY', reasons:['ACCOUNT_AUTHORIZATION_REQUIRED'],
        balance:1000,equity:1001,currency:'USD', mapped_symbol:'GOLD',
        config:{enabled:false,risk_percent:0.5,trades_per_signal:5}}],
      signals:[{id:'DC_FIXTURE',symbol:'XAUUSD',side:'BUY',issued_ms:Date.now(),baskets:[{
        id:'basket',account_id:'a',symbol:'GOLD',state:'ACTIVE',
        entries:[{id:'e1',state:'QUEUED'},{id:'e2',state:'PARTIALLY_FILLED',order:20},
          {id:'e3',state:'FILLED',deal:100},{id:'e4',state:'REJECTED',reason:'SPREAD_LIMIT'}],
      }]}],
    }});
    return route.fulfill({json:path.endsWith('/accounts') ? [] : {}});
  });
  await page.goto('/');
  await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Global execution'})).toBeVisible();
  await expect(page.getByText('LIVE BLOCKED',{exact:true})).toBeVisible();
  await expect(page.getByText('ACCOUNT AUTHORIZATION REQUIRED',{exact:true})).toBeVisible();
  await page.getByText(/4 intended requests/).click();
  await expect(page.getByText(/2 broker accepted · 1 filled · 1 partially filled · 1 rejected/)).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(writes).toEqual([]);
});


test('cancels one existing broker Limit through its basket and account', async ({page}) => {
  const writes: string[] = [];
  await page.route('**/api/v1/**', async route => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    if (path.endsWith('/auth/status')) return route.fulfill({json:{authenticated:true,role:'operator',scope:'operator'}});
    if (req.method() === 'POST') {
      writes.push(path);
      expect(req.postDataJSON()).toEqual({confirmed:true});
      return route.fulfill({status:202,json:{state:'QUEUED'}});
    }
    if (path.endsWith('/basket-engine')) return route.fulfill({json:{
      global_config:{enabled:false}, status:'LIVE ACCOUNT REQUIRED',
      demo_global_config:{enabled:false}, demo_status:'DEMO READY', kill:false, active_baskets:1,
      department_status:'AVAILABLE', signals:[],
      accounts:[{id:'a',login:123,mode:'DEMO',nickname:'Gold demo',broker:'Fixture',
        connected:true,connection:'CONNECTED_READ_ONLY',reasons:[],config:{enabled:false}}],
      pending_limits:[{ticket:234,account_id:'a',basket_id:'one',symbol:'GOLD',type:2,
        price_open:3750,volume_current:.01,sl:3740,tp:3760,cancel_state:writes.length?'QUEUED':null}],
    }});
    return route.fulfill({json:path.endsWith('/accounts') ? [] : {}});
  });
  page.on('dialog', dialog => dialog.accept());
  await page.goto('/');
  await page.getByRole('button',{name:'AI Basket Engine',exact:true}).click();
  const limits = page.getByRole('region',{name:'MT5 pending Limit orders'});
  await expect(limits.getByRole('row',{name:/234.*BUY LIMIT/})).toBeVisible();
  await limits.getByRole('button',{name:'Cancel Limit'}).click();
  await expect(limits.getByText('Cancel QUEUED')).toBeVisible();
  await expect(limits.getByRole('button',{name:'Cancel Limit'})).toBeDisabled();
  expect(writes).toEqual(['/api/v1/basket-engine/accounts/a/baskets/one/limits/234/cancel']);
});
