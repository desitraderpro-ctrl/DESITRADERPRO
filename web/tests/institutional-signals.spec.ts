import { randomBytes } from 'node:crypto';
import { type Page, type WebSocketRoute } from '@playwright/test';
import { test, expect } from './support/isolated';

// Presentation fixtures are confined to mocked test responses. No live ingestion is performed.
function snapshot(signals: any[] = []) {
  return {
    analysis_only: true,
    sources: ['heatcharting', 'tradfye'].map(source => ({ source, label: source === 'heatcharting' ? 'HeatCharting' : 'Tradfye',
      status: signals.length ? 'TEST_REPLAY_ONLY' : 'AWAITING_APPROVED_INTERFACE', instrument: null,
      fields: {quote:false,trade:signals.length > 0,book:false,reference:false}, reason:'No approved vendor event interface connected.', last_event_ms:null, clock_note:'Clock not verified.' })),
    signals, latency: {}, performance: {samples:0,accuracy:null,model:'Test display model'},
    config: {minimum_executions:20,min_confidence:60,group_weights:{footprint:20,delta:20,absorption:20,dom:20,structure:20}},
  };
}
function fixtureSignal(id: string, status = 'CONFIRMED', direction: string | null = 'BUY') {
  return { id, source:'heatcharting', symbol:'XAUUSD', instrument:{symbol:'XAU_TEST',provider:'TEST_REPLAY_ONLY',instrument_type:'SPOT_GOLD',precision:2},
    bias:'BUY',direction,status,tier:'A',timeframe:'M1',entry:2400.25,stop:2399.25,targets:[{price:2402.25,basis:'Verified test POC'}],risk_reward:[2],
    confidence:80,timestamp_ms:1794894600000,updated_ms:1794894601000,source_timestamp:'2026-11-17T13:00:00+05:30',
    evidence:{footprint:{available:true,confirmed:true,score:20,details:{buy_stack:3}},delta:{available:true,confirmed:true,score:20,details:{bar_delta:30}},
      absorption:{available:true,confirmed:true,score:20,details:{structural_response:true}},dom:{available:false,confirmed:false,score:0,details:{reason:'No book data'}},structure:{available:true,confirmed:true,score:20,details:{bullish_reclaim:true}}},
    metrics:{bar_delta:30,rolling_delta:60,session_cvd:80,delta_percentage:20,footprint:'Bullish',absorption:'Bullish',structure:'Bullish'},liquidity_event:'SWEEP',
    explanation:['TEST ONLY: previous session low swept.','TEST ONLY: verified aggressive volume and reclaim.'],history:[{status,timestamp_ms:1794894600000}],performance:{coverage:'TEST_ONLY'},
  };
}
async function mock(page: Page, getSnapshot: () => any, mutations: string[] = [], onSocket?: (socket: WebSocketRoute) => void) {
  await page.routeWebSocket('**/api/v1/institutional/stream', socket => { onSocket?.(socket); socket.send(JSON.stringify(getSnapshot())); });
  await page.route('**/api/v1/**', async route => {
    const endpoint = new URL(route.request().url()).pathname;
    if (!['GET','HEAD'].includes(route.request().method())) mutations.push(endpoint);
    const response = endpoint.endsWith('/auth/status') ? {authenticated:true,role:'operator'}
      : endpoint.endsWith('/institutional/snapshot') ? getSnapshot()
      : endpoint.endsWith('/institutional/config') ? {configuration:route.request().postDataJSON()}
      : endpoint.endsWith('/risk/summary') ? {paused:true} : [];
    await route.fulfill({json:response});
  });
  await page.goto('/');
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
  await page.getByRole('group',{name:'Institutional AI workspaces'}).getByRole('button',{name:'Signals',exact:true}).click();
}

test('empty vendor capabilities stay explicit and removed websites stay absent', async ({page}) => {
  const errors: string[] = []; page.on('pageerror', error => errors.push(error.message));
  await mock(page, () => snapshot());
  await expect(page.getByRole('heading',{name:'No verified institutional signals yet'})).toBeVisible();
  await expect(page.getByText('No approved numerical execution feed is available.', {exact:false})).toBeVisible();
  await expect(page.getByText('No measured samples')).toHaveCount(5);
  const workspaces = page.getByRole('group',{name:'Institutional AI workspaces'});
  for (const name of ['HeatCharting','Tradfye']) {
    await expect(workspaces.getByRole('button',{name,exact:true})).toHaveCount(0);
  }
  await expect(workspaces.getByRole('button',{name:'News Hunter FX',exact:true})).toBeVisible();
  await workspaces.getByRole('button',{name:'Signals',exact:true}).click();
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Signals',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Strategy candidates',exact:true})).toBeVisible();
  await expect(page.getByRole('heading',{name:'Institutional order-flow signals',exact:true})).toBeVisible();
  expect(errors).toEqual([]);
});

test('developing bias is separate from confirmed direction and all references retain source evidence', async ({page}) => {
  const data = snapshot([fixtureSignal('confirmed'), fixtureSignal('developing','DEVELOPING',null),fixtureSignal('sell','CONFIRMED','SELL')]);
  await mock(page, () => data);
  await expect(page.getByRole('button',{name:/Developing · proposed BUY/})).toBeVisible();
  await page.getByLabel('Confirmed direction',{exact:true}).selectOption('BUY');
  await expect(page.getByRole('button',{name:/Developing · proposed BUY/})).toHaveCount(0);
  await expect(page.locator('.record-list article.record')).toHaveCount(1);
  await page.getByRole('button',{name:/BUY · XAUUSD · Tier A/}).click();
  await expect(page.getByText('2026-11-17T13:00:00+05:30',{exact:true})).toBeVisible();
  await expect(page.getByText('TEST_REPLAY_ONLY · SPOT_GOLD',{exact:true})).toBeVisible();
  await expect(page.getByText('TP1: 2,402.25 · Verified test POC · R/R 2',{exact:true})).toBeVisible();
  await expect(page.getByText('DOM · Unavailable · score 0',{exact:false})).toBeVisible();
  await page.getByLabel('Confirmed direction',{exact:true}).selectOption('ALL');
  await page.getByLabel('Signal status',{exact:true}).selectOption('DEVELOPING');
  await expect(page.locator('.record-list article.record')).toHaveCount(1);
  await page.getByLabel('Search institutional signals').fill('unmatched');
  await expect(page.getByRole('heading',{name:'No signals match these filters'})).toBeVisible();
  await page.getByLabel('Search institutional signals').fill('');
  await page.getByRole('button',{name:/Developing · proposed BUY/}).click();
  await page.setViewportSize({width:375,height:900});
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)).toBeFalsy();
});

test('confirmed notifications deduplicate and configuration writes stay in analysis routes', async ({page}) => {
  let data = snapshot([fixtureSignal('old')]); const sockets: WebSocketRoute[] = [], mutations: string[] = [];
  await mock(page, () => data, mutations, socket => sockets.push(socket));
  await expect(page.locator('.record-list article.record')).toHaveCount(1);
  await page.getByLabel('Notify new confirmed signals in this workspace').check();
  data = snapshot([fixtureSignal('new'),fixtureSignal('old')]);
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.getByText('1 new confirmed signal: BUY XAUUSD · tier A · HeatCharting.',{exact:true})).toBeVisible();
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.locator('.record-list article.record')).toHaveCount(2);
  await page.getByRole('button',{name:'Signal settings',exact:true}).click();
  await page.getByLabel('Signal configuration JSON').fill(JSON.stringify({...data.config,min_confidence:65}));
  await page.getByRole('button',{name:'Save signal settings',exact:true}).click();
  await expect(page.getByText('Signal configuration saved.',{exact:false})).toBeVisible();
  expect(mutations).toEqual(['/api/v1/institutional/config']);
});

test('lifecycle updates replace observations and settings errors keep keyboard focus in the editable form', async ({page}) => {
  let data = snapshot([fixtureSignal('event')]); const sockets: WebSocketRoute[] = [], mutations: string[] = [];
  await mock(page, () => data, mutations, socket => sockets.push(socket));
  await expect(page.locator('.record-list article.record')).toHaveCount(1);
  await page.getByLabel('Signal status',{exact:true}).selectOption('ACTIVE');
  data = snapshot([fixtureSignal('event','INVALIDATED')]);
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.getByRole('heading',{name:'No signals match these filters'})).toBeVisible();
  await page.getByLabel('Signal status',{exact:true}).selectOption('INVALIDATED');
  await expect(page.locator('.record-list article.record')).toHaveCount(1);
  await page.getByRole('button',{name:'Signal settings',exact:true}).click();
  await page.getByLabel('Signal configuration JSON').fill('{ invalid JSON');
  await page.getByRole('button',{name:'Save signal settings',exact:true}).click();
  const error = page.getByRole('alert').filter({hasText:'Signal settings were not saved.'});
  await expect(error).toBeVisible(); await expect(error).toBeFocused();
  expect(mutations).toEqual([]);
  await expect(page.getByLabel('Signal configuration JSON')).toHaveAttribute('aria-invalid','true');
  await page.getByLabel('Signal configuration JSON').fill(JSON.stringify(data.config));
  await page.getByRole('button',{name:'Save signal settings',exact:true}).click();
  await expect(page.getByText('Signal configuration saved.',{exact:false})).toBeVisible();
  expect(mutations).toEqual(['/api/v1/institutional/config']);
});

test('real isolated backend exposes no vendor signal without an approved numerical feed', async ({page}) => {
  await page.goto('/');
  await page.getByLabel('Create operator password').fill(randomBytes(24).toString('hex'));
  await page.getByRole('button',{name:'Create private workspace'}).click();
  await page.getByRole('navigation',{name:'Main navigation'}).getByRole('button',{name:'Institutional AI',exact:true}).click();
  await page.getByRole('group',{name:'Institutional AI workspaces'}).getByRole('button',{name:'Signals',exact:true}).click();
  await expect(page.getByRole('heading',{name:'NO_VALID_SETUP'})).toBeVisible();
  await expect(page.getByRole('heading', {name:'Nine-agent XAUUSD scalping signals',exact:true})).toBeVisible();
  await expect(page.getByRole('heading', { name: 'BTCUSDT — MT5', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'XAUUSD — MT5', exact: true })).toBeVisible();
  const response = await page.request.get('/api/v1/institutional/snapshot');
  expect(response.ok()).toBeTruthy();
  const value = await response.json();
  expect(value.analysis_only).toBe(true); expect(value.signals).toEqual([]);
  expect(value.agents).toHaveLength(9);
  expect(value.visual.agents).toEqual([]);
  expect(value.visual.strategy_agents).toHaveLength(9);
  expect(value.sources).toEqual([]);
  expect(value.external_websites_enabled).toBe(false);
  expect(Object.keys(value.instrument_pipelines).sort()).toEqual(['BTCUSDT', 'XAUUSD']);
  expect(value.instrument_pipelines.BTCUSDT.source).toBe('mt5');
  expect(value.instrument_pipelines.XAUUSD.source).toBe('mt5');
});
