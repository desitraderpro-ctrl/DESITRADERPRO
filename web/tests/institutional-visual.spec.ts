import { type Page, type WebSocketRoute } from '@playwright/test';
import { test, expect } from './support/isolated';

// These isolated presentation fixtures test UI contracts. They are not live-source acceptance evidence.
const when = 1794894600000;
const keys = ['heatcharting_observation', 'tradfye_observation', 'structure', 'liquidity', 'orderflow',
  'momentum', 'volatility', 'trap', 'multitimeframe', 'risk', 'consensus'];
const config = { enabled: true, observation_interval_ms: 1000, analysis_interval_ms: 1500, max_age_ms: 5000,
  unchanged_stale_ms: 10000, min_confidence: 60, minimum_evidence_groups: 3, minimum_samples: 4,
  minimum_price_move: .05, max_source_deviation: 1.5, max_spread: 2, stop_buffer: .1, expiry_ms: 60000,
  weights: { structure: 15, liquidity: 15, orderflow: 20, momentum: 10, multitimeframe: 15, source_agreement: 15, risk: 10 } };
function snapshot(): any {
  const signal = { id: 'UI_TEST_ONLY_visual-buy', instrument: 'XAUUSD', direction: 'BUY', bias: 'BUY',
    category: 'MOMENTUM BUY', timeframe: 'M1', status: 'CONFIRMED', origin: 'VISUAL_CONSENSUS',
    entry_zone: [2400, 2400.2], entry: 2400.1, suggested_entry: 2400.1, stop: 2399, tp1: 2401.2, tp2: 2402.3,
    risk_reward: [1, 2], confidence: 71, source_websites: ['heatcharting', 'tradfye'],
    supporting_agents: ['structure'], supporting_evidence: [{ key: 'structure', label: 'Market structure',
      available: true, approved: true, status: 'RUNNING', reasons: ['UI_TEST_ONLY structure interpretation'],
      details: { provenance: 'VISUAL_OBSERVATION' }, observation_ids: ['UI_TEST_ONLY_observation'] }],
    conflicting_evidence: [], created_at_ms: when, last_observation_ms: when, expires_at_ms: when + 60000,
    invalidation_conditions: ['Below suggested structural invalidation'], data_quality: 'VISUAL_OBSERVATION',
    observed_data: { price: 2400.1, provenance: 'UI_TEST_ONLY visible field' },
    ai_interpretation: { structure: 'UI_TEST_ONLY upward response' },
    suggested_trade_levels: { entry: 2400.1, stop: 2399, tp1: 2401.2, tp2: 2402.3 }, lifecycle: [],
  };
  const sources = Object.fromEntries(['heatcharting', 'tradfye'].map(source => [source, { source,
    status: source === 'heatcharting' ? 'READY' : 'HIDDEN', connected: source === 'heatcharting',
    last_observation_ms: when, last_market_change_ms: when, instrument: 'XAUUSD', timeframe: 'M1', observed_price: 2400.1,
    observations_received: 9, observations_processed: 4, capture_ms: 2.25, quality_flags: ['UI_TEST_ONLY visual provenance'],
    capabilities: { visual_observation: { available: source === 'heatcharting', status: source === 'heatcharting' ? 'AVAILABLE' : 'HIDDEN' },
      dom_observation: { available: source === 'heatcharting' }, numerical_feed: { available: false },
      verified_trades: { available: false }, verified_book: { available: false }, verified_source_timestamp: { available: false } } }]));
  return { analysis_only: true, sources: ['heatcharting', 'tradfye'].map(source => ({ source,
    status: 'UNAVAILABLE_APPROVED_INTERFACE', fields: {}, reason: 'UI_TEST_ONLY no numerical feed' })),
    signals: [], agents: [], rejected_signals: [], audit: [], pipeline: {}, config: {}, latency: {}, performance: {},
    visual: { sources, agents: keys.map((key, index) => ({ key, label: key.replaceAll('_', ' '),
      status: index === 4 ? 'WAITING' : 'RUNNING', available: index !== 4, approved: false,
      reasons: [index === 4 ? 'Visible order-flow information unavailable' : 'UI_TEST_ONLY observed evidence analyzed'],
      details: {}, duration_ms: .2, processed: index === 4 ? 0 : 4, errors: 0, last_success_ms: index === 4 ? null : when })),
      observations: [{ id: 'UI_TEST_ONLY_observation', source: 'heatcharting', observed_at_ms: when, instrument: 'XAUUSD',
        timeframe: 'M1', observed_price: 2400.1, method: 'DOM_VISIBLE_TEXT', data_quality: 'VISUAL_OBSERVATION',
        fields: { price: { value: 2400.1, provenance: 'UI_TEST_ONLY visible Price label' } }, quality_flags: [], evidence_id: 'UI_TEST_ONLY_evidence' }],
      signals: [signal], decisions: [{ id: 'UI_TEST_ONLY_wait', direction: 'WAIT', category: 'WAIT / NO TRADE',
        reasons: ['UI_TEST_ONLY fresh independent confirmation missing'], confidence: 20, created_at_ms: when,
        available_evidence: ['structure'], missing_evidence: ['orderflow'], conflicting_evidence: [] }],
      notifications: [], performance: { samples: null, win_rate: null, average_mfe: null, average_mae: null,
        average_reward_risk: null, profit_factor: null, expectancy: null, outcome_source: 'VERIFIED_SUBSEQUENT_QUOTES_ONLY' },
      config, revision: 1 } };
}
async function host(page: Page, get: () => any, sockets: WebSocketRoute[] = []) {
  await page.routeWebSocket('**/api/v1/institutional/stream', socket => { sockets.push(socket); socket.send(JSON.stringify(get())); });
  await page.route('**/api/v1/**', async route => {
    const endpoint = new URL(route.request().url()).pathname;
    await route.fulfill({ json: endpoint.endsWith('/auth/status') ? { authenticated: true, role: 'operator' }
      : endpoint.endsWith('/institutional/snapshot') ? get() : endpoint.endsWith('/risk/summary') ? { paused: true } : [] });
  });
  await page.goto('/');
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: 'Institutional AI', exact: true }).click();
  await page.getByRole('group', { name: 'Institutional AI workspaces' }).getByRole('button', { name: 'Signals', exact: true }).click();
}

test('visual capabilities remain independent of numerical approvals and real snapshot records populate existing filters', async ({ page }) => {
  await host(page, snapshot);
  const visual = page.getByLabel('Live browser observation intelligence', { exact: true });
  const heat = visual.locator('.visual-source-card').filter({ has: page.getByRole('heading', { name: 'HeatCharting', exact: true }) });
  await expect(heat.getByLabel('HeatCharting separate capabilities').locator('li').filter({ hasText: /^Visual observationAvailable/ })).toHaveCount(1);
  await expect(heat.getByLabel('HeatCharting separate capabilities').locator('li').filter({ hasText: /^Numerical market feedUnavailable/ })).toHaveCount(1);
  await expect(visual.getByText('UI_TEST_ONLY fresh independent confirmation missing', { exact: true })).toBeVisible();
  await page.getByRole('navigation', { name: 'Signal intelligence sections' }).getByRole('button', { name: 'Live confirmed signals', exact: true }).click();
  await expect(page.locator('article.record')).toHaveCount(1);
  await page.getByRole('button', { name: /MOMENTUM BUY · XAUUSD · M1/ }).click();
  const breakdown = page.getByLabel('Visual consensus signal breakdown');
  await expect(breakdown.getByText('OBSERVED DATA · visible source information', { exact: true })).toBeVisible();
  await expect(breakdown.getByText('AI INTERPRETATION · analytical findings', { exact: true })).toBeVisible();
  await expect(breakdown.getByText('SUGGESTED TRADE LEVELS · generated references', { exact: true })).toBeVisible();
  await page.getByLabel('Signal source', { exact: true }).selectOption('tradfye');
  await expect(page.locator('article.record')).toHaveCount(1);
  await page.getByRole('navigation', { name: 'Signal intelligence sections' }).getByRole('button', { name: 'Momentum signals', exact: true }).click();
  await expect(page.locator('article.record')).toHaveCount(1);
});

test('eleven visual agents report actual health and streaming changes preserve keyboard focus', async ({ page }) => {
  let data = snapshot(); const sockets: WebSocketRoute[] = [];
  await host(page, () => data, sockets);
  const view = page.getByRole('navigation', { name: 'Signal intelligence sections' }).getByRole('button', { name: 'Agent status', exact: true });
  await view.focus(); await page.keyboard.press('Enter');
  await expect(page.locator('.visual-agent-card')).toHaveCount(11);
  const orderflow = page.locator('.visual-agent-card').filter({ has: page.getByRole('heading', { name: 'orderflow', exact: true }) });
  await expect(orderflow.getByText('Waiting', { exact: true })).toBeVisible();
  await expect(orderflow.getByText('Running', { exact: true })).toHaveCount(0);
  data = { ...data, visual: { ...data.visual, agents: data.visual.agents.map((agent: any) => agent.key === 'momentum'
    ? { ...agent, status: 'ERROR', errors: 1, reasons: ['UI_TEST_ONLY visual worker error'] } : agent) } };
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.getByText('UI_TEST_ONLY visual worker error', { exact: true })).toBeVisible();
  await expect(view).toBeFocused();
  await page.setViewportSize({ width: 375, height: 950 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1)).toBeFalsy();
});

test('visual settings update only the visual analysis endpoint and errors keep recoverable focus', async ({ page }) => {
  await host(page, snapshot); const saved: any[] = [];
  await page.route('**/api/v1/institutional/visual/config', async route => {
    saved.push(route.request().postDataJSON()); await route.fulfill({ json: { config: saved.at(-1) } });
  });
  await page.getByRole('button', { name: 'Visual analysis settings', exact: true }).click();
  await page.getByLabel('Minimum visual evidence score', { exact: true }).fill('65');
  await page.getByLabel('Browser observation interval (ms)', { exact: true }).fill('750');
  await page.getByRole('button', { name: 'Save visual analysis settings', exact: true }).click();
  await expect(page.getByText('Visual analysis settings saved.', { exact: true })).toBeVisible();
  expect(saved).toHaveLength(1); expect(saved[0]).toMatchObject({ min_confidence: 65, observation_interval_ms: 750, enabled: true });
  await page.getByRole('button', { name: 'Visual analysis settings', exact: true }).click();
  await page.route('**/api/v1/institutional/visual/config', route => route.fulfill({ status: 422, json: { detail: 'UI_TEST_ONLY observation interval rejected' } }));
  await page.getByRole('button', { name: 'Save visual analysis settings', exact: true }).click();
  await expect(page.getByText('UI_TEST_ONLY observation interval rejected', { exact: true })).toBeFocused();
});

test('notifications are opt-in, missing visual snapshots never invent health, and outcomes stay unavailable', async ({ page }) => {
  let data = snapshot(); const sockets: WebSocketRoute[] = [];
  await host(page, () => data, sockets);
  await page.getByLabel('Notify new confirmed signals in this workspace', { exact: true }).check();
  data = { ...data, visual: { ...data.visual, notifications: [{ id: 'UI_TEST_ONLY_disconnect', type: 'SOURCE_DISCONNECTED',
    source: 'tradfye', message: 'UI_TEST_ONLY Tradfye observation disconnected', timestamp_ms: when + 1000 }] } };
  sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.locator('.visual-announcement')).toHaveText('UI_TEST_ONLY Tradfye observation disconnected');
  await page.getByText('Visual signal outcome research · verified subsequent quotes only', { exact: true }).click();
  await expect(page.locator('.institutional-visual').locator('dl').filter({ hasText: 'Observed win rate' })).toContainText('Unavailable');
  data = { ...data, visual: undefined }; sockets.forEach(socket => socket.send(JSON.stringify(data)));
  await expect(page.getByRole('heading', { name: 'Browser observation telemetry unavailable', exact: true })).toBeVisible();
  await expect(page.locator('.visual-agent-card')).toHaveCount(0);
  await expect(page.locator('article.record')).toHaveCount(0);
});

test('Windows host HTTP failures identify non-JSON status without rendering response HTML', async ({ page }) => {
  await host(page, snapshot);
  await page.route('**/api/v1/trading/pause', route => route.fulfill({ status: 502, contentType: 'text/html', body: '<h1>PRIVATE_RESPONSE_TEST_ONLY</h1>' }));
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('button', { name: 'Command Center', exact: true }).click();
  await page.getByRole('button', { name: 'Pause new entries', exact: true }).click();
  await expect(page.getByText('The Windows host returned a non-JSON response (HTTP 502).', { exact: false })).toBeVisible({ timeout: 12000 });
  await expect(page.getByText('PRIVATE_RESPONSE_TEST_ONLY', { exact: false })).toHaveCount(0);
});

test('original source identity and scoped timeframes display only supplied provenance', async ({ page }) => {
  const data = snapshot();
  const identity = { original_symbol: 'XAU', instrument_description: 'Gold Spot / U.S. Dollar',
    mapping_basis: 'OBSERVED_HEATCHARTING_XAU_GOLD_SPOT_US_DOLLAR_LEGEND' };
  data.visual.sources.heatcharting = { ...data.visual.sources.heatcharting, ...identity };
  data.visual.sources.tradfye = { ...data.visual.sources.tradfye,
    timeframe_context: { shared_timeframe: 'M1', profile_timeframe: 'M30' } };
  data.visual.observations[0] = { ...data.visual.observations[0], ...identity };
  await host(page, () => data);
  const visual = page.getByLabel('Live browser observation intelligence', { exact: true });
  const heat = visual.locator('.visual-source-card').filter({ has: page.getByRole('heading', { name: 'HeatCharting', exact: true }) });
  const provenance = heat.getByLabel('Observed instrument provenance', { exact: true });
  await expect(provenance.getByText('Original displayed ticker', { exact: true })).toBeVisible();
  await expect(provenance.getByText('XAU', { exact: true })).toBeVisible();
  await expect(provenance.getByText('Gold Spot / U.S. Dollar', { exact: true })).toBeVisible();
  await expect(provenance.getByText(identity.mapping_basis, { exact: true })).toBeVisible();
  await expect(provenance.getByText('Observed chart timeframe', { exact: true })).toHaveCount(0);
  const trad = visual.locator('.visual-source-card').filter({ has: page.getByRole('heading', { name: 'Tradfye', exact: true }) });
  const tradProvenance = trad.getByLabel('Observed instrument provenance', { exact: true });
  await expect(tradProvenance.getByText('Observed shared chart timeframe', { exact: true })).toBeVisible();
  await expect(tradProvenance.getByText('M1', { exact: true })).toBeVisible();
  await expect(tradProvenance.getByText('Observed profile-local timeframe', { exact: true })).toBeVisible();
  await expect(tradProvenance.getByText('M30', { exact: true })).toBeVisible();
  await expect(tradProvenance.getByText('Original displayed ticker', { exact: true })).toHaveCount(0);
  await visual.getByText('Recent actual browser observations · 1 records', { exact: true }).click();
  const observation = visual.locator('details.visual-breakdown').filter({ has: page.getByText('Observation ID: UI_TEST_ONLY_observation', { exact: false }) });
  await observation.locator('summary').first().click();
  await expect(observation.getByLabel('Observed instrument provenance', { exact: true })).toContainText('XAU');
  await expect(observation.getByLabel('Observed instrument provenance', { exact: true })).toContainText('Gold Spot / U.S. Dollar');
});
